"""Trusted Python plugins only. In-process execution provides no sandbox."""
import asyncio
import inspect
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from app.core.errors import (
    EngineError, FROZEN_PROVIDER_UNAVAILABLE, METHOD_EXECUTION_ERROR,
    METHOD_OUTPUT_INVALID, PLUGIN_LOAD_FAILED,
)
from app.methods.base import (
    MethodBusinessError, MethodCancelled, MethodExecutionError, MethodResult,
    MethodTimeoutError, normalize_method_output,
)
from .backend import (
    Invocation, InvocationHost, InvocationResult, MethodDescriptor,
    MethodRef, PackageRef, PluginKey, json_copy,
)
from .loader import _purge_modules, check_requirements, load_plugin


class InProcessBackend:
    def __init__(self):
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(thread_name_prefix="duracron-plugin")
        self._loaded = {}
        self._loading = {}
        self._active = {}
        self._pins = {}
        self._retiring = set()
        self._closed = False

    def load(self, package: PackageRef) -> None:
        key = package.key
        with self._lock:
            if self._closed or key in self._retiring:
                raise EngineError(PLUGIN_LOAD_FAILED, "Plugin backend unavailable")
            if key in self._loaded:
                return
            existing = self._loading.get(key)
            if existing is None:
                future = self._loading[key] = Future()
        if existing is not None:
            return existing.result()
        runtime = None
        try:
            check_requirements(package.location)
            runtime = load_plugin(package.location, package.manifest,
                                  plugin_id=key.plugin_id, version=key.plugin_version)
            import importlib
            runtime.functions={}
            for desc in package.manifest.get("functions",[]):
                mod,attr=desc["entrypoint"].split(":")
                try:
                    fn=getattr(importlib.import_module(runtime.module_name+"."+mod),attr)
                    inspect.signature(fn).bind(*([None]*len(desc["parameters"])))
                except Exception as exc:
                    raise EngineError(PLUGIN_LOAD_FAILED,"Invalid Function entrypoint") from exc
                if not callable(fn) or inspect.iscoroutinefunction(fn):
                    raise EngineError(PLUGIN_LOAD_FAILED,"Expected synchronous Function")
                runtime.functions[(desc["function_id"],desc["version"])]=(fn,desc)
            expected = {(m["method_id"], m["version"]) for m in package.manifest["methods"]}
            if set(runtime.methods) != expected:
                raise EngineError(PLUGIN_LOAD_FAILED, "Loaded methods differ from manifest")
            with self._lock:
                if self._closed or key in self._retiring:
                    raise EngineError(PLUGIN_LOAD_FAILED, "Plugin unloaded during initialization")
                runtime.asset_index = package.manifest.get("_asset_index", {})
                self._loaded[key] = runtime
                self._loading.pop(key)
                future.set_result(None)
        except BaseException as exc:
            if runtime:
                _purge_modules(runtime.module_name)
            with self._lock:
                self._loading.pop(key, None)
                self._retiring.discard(key)
                future.set_exception(exc)
            raise

    def evaluate_function(self, call):
        from app.functions.registry import arguments
        from app.task_engine.schema import validate_schema

        if call.cancelled is not None and call.cancelled():
            raise MethodCancelled()
        if call.remaining_budget is not None and call.remaining_budget < 0:
            raise EngineError("EXPRESSION_LIMIT_EXCEEDED", "Expression budget exhausted")
        binding = call.binding
        key = PluginKey(binding["provider_id"], binding["provider_version"])
        with self._lock:
            runtime = self._loaded.get(key)
            entry = runtime.functions.get((binding["function_id"], binding["version"])) if runtime else None
            if entry is None:
                raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, "Pinned function unavailable")
            fn, desc = entry
        args = arguments(desc, json_copy(list(call.args)))
        if call.cancelled is not None and call.cancelled():
            raise MethodCancelled()
        result = json_copy(fn(*args))
        if call.cancelled is not None and call.cancelled():
            raise MethodCancelled()
        if validate_schema(desc["return_schema"], result):
            raise EngineError("FUNCTION_OUTPUT_INVALID", "Unexpected output")
        return result

    def get_methods(self, key: PluginKey):
        with self._lock:
            runtime = self._loaded.get(key)
            if not runtime or key in self._retiring:
                return ()
        return tuple(MethodDescriptor(
            MethodRef(key.plugin_id, key.plugin_version, mid, version),
            json_copy(method.__duracron_meta__),
        ) for (mid, version), method in runtime.methods.items())

    def unload(self, key):
        with self._lock:
            if self._pins.get(key) or key in self._loading:
                self._retiring.add(key)
                return
            self._retiring.discard(key)
            runtime = self._loaded.pop(key, None)
            if runtime:
                _purge_modules(runtime.module_name)

    def _release(self, key):
        with self._lock:
            self._pins[key] -= 1
            if self._pins[key] == 0:
                del self._pins[key]
                if key in self._retiring:
                    self.unload(key)

    def cancel(self, invocation_id):
        with self._lock:
            active = self._active.get(invocation_id)
        if active:
            host, task = active
            host.cancel()
            if not task.done() and not task.get_loop().is_closed():
                task.get_loop().call_soon_threadsafe(task.cancel)

    async def execute(self, request: Invocation, host: InvocationHost) -> InvocationResult:
        ref = request.ref
        key = ref.key
        with self._lock:
            runtime = self._loaded.get(key)
            method = runtime and runtime.methods.get((ref.method_id, ref.method_version))
            if not method or key in self._retiring or self._closed:
                raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, "Pinned method unavailable")
            if request.invocation_id in self._active:
                raise ValueError("Duplicate invocation ID")
            self._active[request.invocation_id] = (host, asyncio.current_task())
            self._pins[key] = self._pins.get(key, 0) + 1
        try:
            ctx = host.context_for(request, runtime.asset_index)
            ctx.raise_if_cancelled()
            fn = method.fn
            if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(getattr(fn, "__call__", None)):
                raw = await fn(ctx, request.inputs)
            else:
                # A cancelled asyncio wrapper does not terminate the Python thread.
                # A separate pin lasts until the concurrent future actually completes.
                with self._lock:
                    future = self._pool.submit(fn, ctx, request.inputs)
                    self._pins[key] += 1
                future.add_done_callback(lambda _: self._release(key))
                raw = await asyncio.wrap_future(future)
                if inspect.isawaitable(raw):
                    raw = await raw
            result = normalize_method_output(raw)
            if result.error is not None and not isinstance(result.error, dict):
                raise MethodExecutionError(METHOD_OUTPUT_INVALID, "Invalid plugin error object")
        except MethodBusinessError as exc:
            result = MethodResult.business_error(exc.code, exc.message, exc.details)
        except (MethodExecutionError, EngineError) as exc:
            result = MethodResult.execution_error(exc.code, exc.message, exc.details)
        except (MethodTimeoutError, TimeoutError) as exc:
            result = MethodResult.timeout(str(exc))
        except MethodCancelled:
            result = MethodResult.cancelled()
        except asyncio.CancelledError:
            host.cancel()
            raise
        except Exception as exc:
            result = MethodResult.execution_error(METHOD_EXECUTION_ERROR, f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._active.pop(request.invocation_id, None)
                self._release(key)
        try:
            return InvocationResult(**json_copy(vars(result)))
        except (TypeError, ValueError):
            return InvocationResult("execution_error", error={
                "code": METHOD_OUTPUT_INVALID, "message": "Invalid JSON plugin output", "details": []})

    async def shutdown(self):
        self.close()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            calls = list(self._active)
            keys = list(self._loaded)
        for invocation_id in calls:
            self.cancel(invocation_id)
        for key in keys:
            self.unload(key)
        self._pool.shutdown(wait=False, cancel_futures=True)
