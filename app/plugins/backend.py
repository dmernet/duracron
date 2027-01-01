"""Value contract shared by the worker and node test runner. Hosts never cross the wire."""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable, Protocol

from app.methods.base import MethodCancelled, MethodContext, MethodResult


def json_copy(value):
    return json.loads(json.dumps(value, allow_nan=False, ensure_ascii=False))


@dataclass(frozen=True)
class PluginKey:
    plugin_id: str
    plugin_version: str


@dataclass(frozen=True)
class PackageRef:
    key: PluginKey
    location: str
    manifest: dict


@dataclass(frozen=True)
class MethodRef:
    plugin_id: str
    plugin_version: str
    method_id: str
    method_version: str

    @property
    def key(self):
        return PluginKey(self.plugin_id, self.plugin_version)


@dataclass(frozen=True)
class MethodDescriptor:
    ref: MethodRef
    metadata: dict


@dataclass(frozen=True)
class Invocation:
    invocation_id: str
    ref: MethodRef
    inputs: dict
    context: dict
    timeout_seconds: float | None

    def to_dict(self):
        return json_copy(asdict(self))

    @classmethod
    def from_dict(cls, value):
        data = json_copy(value)
        data["ref"] = MethodRef(**data["ref"])
        return cls(**data)


@dataclass(frozen=True)
class InvocationResult:
    status: str
    output: object = None
    error: dict | None = None

    def to_dict(self):
        return json_copy(vars(self))

    @classmethod
    def from_dict(cls, data):
        return cls(**json_copy(data))


class InvocationHost:
    """Attempt-local capabilities. Revoke on abandonment even if a thread survives."""
    def __init__(self, ctx: MethodContext):
        self._ctx = ctx
        self._closed = threading.Event()

    def close(self):
        self._closed.set()

    def is_cancelled(self):
        return self._closed.is_set() or self._ctx.is_cancelled()

    def cancel(self):
        self._ctx.cancel_event.set()

    def _call(self, hook, *args):
        if self.is_cancelled():
            raise MethodCancelled()
        return hook(*args)

    def resolve_secret(self, name):
        return self._call(self._ctx.secret_resolver, name)

    def read_artifact(self, artifact_id):
        return self._call(self._ctx.artifact_reader, artifact_id)

    def store_artifact(self, name, data, content_type):
        return self._call(self._ctx.artifact_storer, name, data, content_type)

    def log(self, level, message, redaction):
        return self._call(self._ctx.node_log_sink, level, message, redaction)

    def context_for(self, request: Invocation, index=None) -> MethodContext:
        from app.assets import AssetURLs
        from types import SimpleNamespace
        ctx = self._ctx
        assets = None
        if ctx.asset_settings:
            urls = AssetURLs(ctx.asset_settings, request.ref, index or {})
            assets = SimpleNamespace(url=lambda name: self._call(urls.url, name))
        return MethodContext(
            assets=assets, stream=ctx.stream,
            open_artifact_reader=(lambda aid: self._call(ctx.open_artifact_reader, aid))
                if ctx.open_artifact_reader else None,
            stage_artifact=(lambda name, mime: self._call(ctx.stage_artifact, name, mime))
                if ctx.stage_artifact else None,
            **request.context, timeout=request.timeout_seconds, cancel_event=ctx.cancel_event,
            _started_at=ctx._started_at, redaction=ctx.redaction, secret_refs=ctx.secret_refs,
            secret_resolver=self.resolve_secret if ctx.secret_resolver else None,
            artifact_reader=self.read_artifact if ctx.artifact_reader else None,
            artifact_storer=self.store_artifact if ctx.artifact_storer else None,
            node_log_sink=self.log if ctx.node_log_sink else None,
        )


@dataclass(frozen=True)
class FunctionCall:
    """Immutable inputs for one pure Function evaluation outside a transaction."""

    binding: dict
    args: tuple
    metadata: dict = field(default_factory=dict)
    cancelled: Callable[[], bool] | None = None
    remaining_budget: int | None = None

    def to_dict(self):
        return {
            "binding": json_copy(self.binding),
            "args": json_copy(list(self.args)),
            "metadata": json_copy(self.metadata),
            "remaining_budget": self.remaining_budget,
        }


class PluginExecutionBackend(Protocol):
    def load(self, package: PackageRef) -> None: ...
    def get_methods(self, key: PluginKey) -> tuple[MethodDescriptor, ...]: ...
    async def execute(self, request: Invocation, host: InvocationHost) -> InvocationResult: ...
    def cancel(self, invocation_id: str) -> None: ...
    def evaluate_function(self, call: FunctionCall) -> object: ...
    def unload(self, key: PluginKey) -> None: ...
    async def shutdown(self) -> None: ...


async def invoke_plugin(backend: PluginExecutionBackend, ref: MethodRef, ctx: MethodContext,
                        inputs: dict) -> MethodResult:
    identity = {k: getattr(ctx, k) for k in (
        "run_id", "task_id", "task_version", "node_id", "execution_id", "attempt",
        "trigger_source", "parent_run_id", "idempotency_key")}
    request = Invocation(str(uuid.uuid4()), ref, json_copy(inputs), identity, ctx.timeout)
    host = InvocationHost(ctx)
    if host.is_cancelled():
        return MethodResult.cancelled()
    task = asyncio.create_task(backend.execute(request, host))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.05)
            if host.is_cancelled():
                return MethodResult.cancelled()
        if task.cancelled() or host.is_cancelled():
            return MethodResult.cancelled()
        result = task.result()
        return MethodResult(**result.to_dict())
    finally:
        host.close()
        if not task.done():
            host.cancel()
            backend.cancel(request.invocation_id)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
