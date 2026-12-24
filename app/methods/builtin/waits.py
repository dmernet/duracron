"""Built-in durable wait methods (document 14): core.delay@1.1.0, core.wait_for_signal@1.0.0."""
from __future__ import annotations

import time
from typing import Any

from app.core.errors import (
    DELAY_INVALID_SECONDS,
    DELAY_LIMIT_EXCEEDED,
    SIGNAL_INPUT_INVALID,
    EngineError,
)
from app.core.utils import ts_to_iso
from app.methods.base import BaseMethod, MethodBusinessError, MethodContext, MethodSuspension


class DelayMethodV11(BaseMethod):
    method_id = "core.delay"
    version = "1.1.0"
    name = "Durable Delay"
    description = "Durable delay that releases the worker while waiting (no job/lease held)."
    input_schema = {
        "type": "object",
        "required": ["seconds"],
        "properties": {"seconds": {"type": "number"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 60.0
    retry_policy = {"max_attempts": 1, "delay_seconds": 0}
    idempotency = "execution_id"
    side_effect = False

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        seconds = inputs.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise MethodBusinessError(DELAY_INVALID_SECONDS, "seconds must be a number")
        seconds = float(seconds)
        if seconds < 0:
            raise MethodBusinessError(DELAY_INVALID_SECONDS, "seconds must be >= 0")
        max_seconds = float(self._settings.max_delay_seconds)
        if seconds > max_seconds:
            raise MethodBusinessError(DELAY_LIMIT_EXCEEDED, f"seconds exceeds {max_seconds}")
        now = time.time()
        if seconds == 0:
            return {"waited_seconds": 0, "deadline_at": ts_to_iso(now)}
        raise MethodSuspension("delay", wait_deadline_at=now + seconds)


class WaitForSignalMethod(BaseMethod):
    method_id = "core.wait_for_signal"
    version = "1.0.0"
    name = "Wait for Signal"
    description = "Durable wait for a named signal (document 14)."
    input_schema = {
        "type": "object",
        "required": ["signal_name"],
        "properties": {
            "signal_name": {"type": "string"},
            "timeout_seconds": {"type": "number"},
        },
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 60.0
    retry_policy = {"max_attempts": 1, "delay_seconds": 0}
    idempotency = "execution_id"
    side_effect = False

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        signal_name = inputs.get("signal_name")
        if not isinstance(signal_name, str):
            raise MethodBusinessError(SIGNAL_INPUT_INVALID, "signal_name must be a string")
        timeout_seconds = inputs.get("timeout_seconds")
        if timeout_seconds is None:
            timeout_seconds = min(
                float(self._settings.default_signal_timeout_seconds),
                float(self._settings.max_signal_timeout_seconds),
            )
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or float(timeout_seconds) != int(timeout_seconds):
            raise MethodBusinessError(SIGNAL_INPUT_INVALID, "timeout_seconds must be an integer")
        timeout_seconds = int(timeout_seconds)
        if timeout_seconds < 1 or timeout_seconds > int(self._settings.max_signal_timeout_seconds):
            raise MethodBusinessError(SIGNAL_INPUT_INVALID, "timeout_seconds is out of range")
        now = time.time()
        deadline = now + timeout_seconds
        raise MethodSuspension(
            "signal", wait_signal_name=signal_name, wait_deadline_at=deadline,
            event_data={"signal_name": signal_name, "deadline_at": ts_to_iso(deadline)},
        )
