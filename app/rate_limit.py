"""One fixed-window counter per route, scoped to an Engine."""
import math
import threading
from typing import Protocol


class RateLimitBackend(Protocol):
    def check_and_consume(self, route_id: str, limit: int, now: float) -> tuple[bool, int]: ...


class InMemoryRateLimitBackend:
    def __init__(self):
        self._lock = threading.Lock()
        self._window = None
        self._counts: dict[str, int] = {}

    def check_and_consume(self, route_id: str, limit: int, now: float) -> tuple[bool, int]:
        if limit <= 0:
            return True, 0
        window = math.floor(now / 60)
        with self._lock:
            if self._window != window:
                self._window = window
                self._counts.clear()
            count = self._counts.get(route_id, 0)
            if count >= limit:
                return False, math.ceil(60 * (window + 1) - now)
            self._counts[route_id] = count + 1
            return True, 0
