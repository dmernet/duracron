"""Built-in Worker Pool: claims Jobs, executes Methods, commits results.

Workers follow the lease + fencing contract (spec 4.5):
- renew the lease periodically through the backend;
- observe cooperative cancellation and mark the MethodContext cancel event;
- never commit a result after the lease is lost (the backend rejects stale
  fencing tokens with JOB_LEASE_LOST anyway).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from typing import Any, Optional

from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.core.errors import (
    FROZEN_PROVIDER_UNAVAILABLE,
    JOB_LEASE_LOST,
    METHOD_EXECUTION_ERROR,
    METHOD_INPUT_INVALID,
    METHOD_OUTPUT_INVALID,
    NODE_EXECUTION_CONFLICT,
    NODE_OUTPUT_TOO_LARGE,
    EngineError,
)
from app.core.logging import get_logger, kv
from app.core.utils import compact_json_bytes
from app.execution.interface import ClaimedJob, CommitOutcome, FailureInfo
from app.methods.base import (
    MethodBusinessError,
    MethodCancelled,
    MethodContext,
    MethodExecutionError,
    MethodResult,
    MethodSuspension,
    MethodTimeoutError,
    normalize_method_output,
)
from app.task_engine.schema import validate_schema
from app.plugins.backend import invoke_plugin
from app.execution.resolve import redact_value, resolve_method_inputs

logger = get_logger("worker")

DEFAULT_RETRY_ON = ["execution_error", "timeout"]


def _error_dict(code: str, message: str, details: Optional[list] = None) -> dict:
    return {"code": code, "message": message, "details": details or []}


class WorkerPool:
    def __init__(self, backend: Any, settings: Settings, registry: Any,
                 secret_service: Any = None, artifact_service: Any = None,
                 log_service: Any = None, plugins=None) -> None:
        self.plugins = plugins
        self.backend = backend
        self.settings = settings
        self.registry = registry
        self.secret_service = secret_service
        self.artifact_service = artifact_service
        self.log_service = log_service
        self._tasks: list[asyncio.Task] = []
        self._stop: Optional[asyncio.Event] = None
        self.started = False
        self.active_jobs = 0
        self.worker_ids: list[str] = []
        self._worker_info: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self.started:
            return
        self._stop = asyncio.Event()
        self._tasks = []
        self.worker_ids = []
        count = max(1, int(self.settings.worker_count or 1))
        for i in range(count):
            wid = f"worker-{i}-{uuid.uuid4().hex[:6]}"
            self.worker_ids.append(wid)
            self._tasks.append(asyncio.create_task(self._worker_loop(wid), name=wid))
        self.started = True

    async def stop(self, grace: float = 5.0) -> None:
        if not self.started:
            return
        assert self._stop is not None
        self._stop.set()
        tasks = [t for t in self._tasks if not t.done()]
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=grace)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._tasks = []
        self.started = False

    def any_alive(self) -> bool:
        return self.started and any(not t.done() for t in self._tasks)

    def worker_snapshot(self) -> list[dict]:
        from app.core.utils import ts_to_iso

        out = []
        for wid in self.worker_ids:
            info = self._worker_info.get(wid, {})
            out.append({
                "worker_id": wid,
                "alive": self.started,
                "current_job_id": info.get("current_job_id"),
                "last_heartbeat_at": ts_to_iso(info.get("last_heartbeat_at")),
            })
        return out

    # ------------------------------------------------------------------
    async def _sleep(self, seconds: float) -> None:
        assert self._stop is not None
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=max(0.01, seconds))
        except asyncio.TimeoutError:
            pass

    async def _worker_loop(self, worker_id: str) -> None:
        assert self._stop is not None
        self._worker_info.setdefault(worker_id, {"current_job_id": None, "last_heartbeat_at": None})
        poll = max(0.01, float(self.settings.worker_poll_interval or 0.05))
        _queue_paused_cache: dict[str, Any] = {"value": False, "at": 0.0}
        while not self._stop.is_set():
            import time as _time
            now_mono = _time.monotonic()
            if now_mono - _queue_paused_cache["at"] > 0.25:
                from app.runtime import QUEUE_PAUSED, get_flag
                try:
                    _queue_paused_cache["value"] = await asyncio.to_thread(get_flag, self.backend.db, QUEUE_PAUSED)
                except Exception:  # noqa: BLE001
                    _queue_paused_cache["value"] = False
                _queue_paused_cache["at"] = now_mono
            if _queue_paused_cache["value"]:
                await self._sleep(poll)
                continue
            try:
                job = await asyncio.to_thread(
                    self.backend.claim_job, worker_id, float(self.settings.lease_seconds)
                )
            except Exception:  # noqa: BLE001
                logger.exception("worker %s failed to claim a job", worker_id)
                await self._sleep(poll)
                continue
            if job is None:
                await self._sleep(poll)
                continue
            self.active_jobs += 1
            self._worker_info.setdefault(worker_id, {})["current_job_id"] = job.job_id
            try:
                await self._process_job(worker_id, job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("worker %s crashed while processing job %s", worker_id, job.job_id)
            finally:
                self._worker_info.setdefault(worker_id, {})["current_job_id"] = None
                self.active_jobs -= 1

    # ------------------------------------------------------------------
    async def _commit(self, fn, job, *args):
        """Retry only fenced persistence. The provider result is already available."""
        for attempt in range(3):
            try:
                return await asyncio.to_thread(fn, job, *args)
            except DBAPIError:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))

    async def _process_job(self, worker_id: str, job: ClaimedJob) -> None:
        cancel_event = threading.Event()
        lease_lost = asyncio.Event()
        hb_task = asyncio.create_task(self._heartbeat(worker_id, job, lease_lost, cancel_event))
        watch_task = asyncio.create_task(self._cancel_watch(job, cancel_event, lease_lost))
        try:
            if job.node_type == "response":
                if lease_lost.is_set():
                    return
                try:
                    outcome = await self._commit(
                        self.backend.commit_leaf_success, job, worker_id, job.lease_version, job.input
                    )
                except EngineError as exc:
                    logger.warning("response commit rejected: %s %s", exc.code, exc.message)
                    return
                self._log_outcome(worker_id, job, outcome)
                return
            await self._execute_method(worker_id, job, cancel_event, lease_lost)
        finally:
            for t in (hb_task, watch_task):
                t.cancel()
            await asyncio.gather(hb_task, watch_task, return_exceptions=True)

    async def _heartbeat(self, worker_id: str, job: ClaimedJob, lease_lost: asyncio.Event,
                         cancel_event: threading.Event) -> None:
        interval = max(0.05, float(self.settings.heartbeat_seconds or 10.0))
        while True:
            await asyncio.sleep(interval)
            if lease_lost.is_set():
                return
            try:
                ok = await asyncio.to_thread(
                    self.backend.renew_lease, job.job_id, worker_id, job.lease_version,
                    float(self.settings.lease_seconds),
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("lease renewal failed for job %s", job.job_id)
                ok = False
            import time as _time
            self._worker_info.setdefault(worker_id, {})["last_heartbeat_at"] = _time.time()
            if not ok:
                lease_lost.set()
                cancel_event.set()
                logger.warning(
                    "lease lost for job %s (%s)", job.job_id,
                    kv({"worker_id": worker_id, "lease_version": job.lease_version}),
                )
                return

    async def _cancel_watch(self, job: ClaimedJob, cancel_event: threading.Event, lease_lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(0.1)
            if lease_lost.is_set():
                return
            try:
                cancelled = await asyncio.to_thread(
                    self.backend.is_execution_cancelled, job.run_id, job.execution_id
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                cancelled = False
            if cancelled:
                cancel_event.set()

    # ------------------------------------------------------------------
    # method execution
    # ------------------------------------------------------------------
    def _retry_cfg(self, job: ClaimedJob) -> dict:
        cfg = job.node_config or {}
        return cfg.get("retry") if isinstance(cfg.get("retry"), dict) else {}

    def _make_artifact_storer(self, job: ClaimedJob):
        """Bind run/node/actor metadata to the artifact store for a node invocation."""
        if self.artifact_service is None:
            return None
        artifact_service = self.artifact_service
        run = job.run or {}

        def _store(name, data, content_type="application/octet-stream"):
            return artifact_service.store(
                name, data, content_type,
                run_id=job.run_id, node_id=job.node_id,
                created_by=run.get("triggered_by", "anonymous"),
            )

        return _store

    def _make_log_sink(self, job: ClaimedJob):
        """Bind execution identity + redaction to the node log writer."""
        if self.log_service is None:
            return None
        from app.observability import ExecutionLogs
        return ExecutionLogs(self.log_service, job)

    def _build_failure(self, job: ClaimedJob, meta: dict, *, status: str, error: dict,
                       allow_retry: bool = True) -> FailureInfo:
        retry_cfg = self._retry_cfg(job)
        meta_retry = meta.get("retry_policy") or {}
        retry_on = retry_cfg.get("retry_on") or meta_retry.get("retry_on") or list(DEFAULT_RETRY_ON)
        delay = retry_cfg.get("delay_seconds")
        if delay is None:
            delay = meta_retry.get("delay_seconds", 0.0)
        return FailureInfo(
            status=status,
            error=error,
            retry_on=list(retry_on),
            side_effect=bool(meta.get("side_effect")),
            idempotency=meta.get("idempotency") or "none",
            client_key_present=bool(job.run.get("idempotency_key")),
            allow_retry=allow_retry,
            delay_seconds=float(delay or 0.0),
        )

    async def _execute_method(self, worker_id: str, job: ClaimedJob, cancel_event: threading.Event,
                              lease_lost: asyncio.Event) -> None:
        cfg = job.node_config or {}
        method_id = cfg.get("method_id")
        method_version = cfg.get("method_version")
        snapshot = job.dependency_snapshot or {}
        deps = snapshot.get("methods") or []
        dep = None
        for d in deps:
            if d.get("method_id") == method_id and (d.get("method_version") or d.get("version")) == method_version:
                dep = d
                break
        if dep is None:
            await self._commit_interrupt(worker_id, job, lease_lost, _error_dict(
                FROZEN_PROVIDER_UNAVAILABLE,
                f"Method {method_id}@{method_version} is not present in the run dependency snapshot",
                [{"method_id": method_id, "method_version": method_version}],
            ))
            return
        try:
            resolved = await asyncio.to_thread(self.registry.resolve_for_frozen_run, dep)
        except EngineError as exc:
            if exc.code == FROZEN_PROVIDER_UNAVAILABLE:
                await self._commit_interrupt(worker_id, job, lease_lost, _error_dict(
                    FROZEN_PROVIDER_UNAVAILABLE, exc.message, exc.details or []
                ))
                return
            failure = self._build_failure(
                job, {}, status="execution_error",
                error=_error_dict(exc.code, exc.message, exc.details or []), allow_retry=False,
            )
            await self._commit_failure(worker_id, job, lease_lost, failure)
            return

        meta = resolved.method or {}
        meta_retry = meta.get("retry_policy") or {}
        side_effect = bool(meta.get("side_effect"))
        idempotency = meta.get("idempotency") or "none"

        # resolve $secret / $artifact references before input schema validation (docs 06/07)
        resolved_input = job.input
        redaction: set = set()
        secret_refs: list = []
        if self.secret_service is not None or self.artifact_service is not None:
            try:
                resolved_input, redaction, secret_refs = resolve_method_inputs(
                    job.input, self.secret_service, self.artifact_service
                )
            except MethodBusinessError as exc:
                failure = self._build_failure(
                    job, meta, status="business_error",
                    error=_error_dict(exc.code, exc.message, exc.details or []),
                    allow_retry=False,
                )
                await self._commit_failure(worker_id, job, lease_lost, failure)
                return

        # input schema validation (business error, not retried)
        input_errors = validate_schema(meta.get("input_schema") or {}, resolved_input)
        if input_errors:
            failure = self._build_failure(
                job, meta, status="business_error",
                error=_error_dict(METHOD_INPUT_INVALID, "Method input validation failed",
                                  [{"field": e} for e in input_errors]),
                allow_retry=False,
            )
            await self._commit_failure(worker_id, job, lease_lost, failure)
            return

        timeout = cfg.get("timeout")
        if timeout is None:
            timeout = meta.get("timeout") or 30.0
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = 30.0

        idem_key = ""
        if idempotency == "execution_id":
            idem_key = job.execution_id
        elif idempotency == "client_key":
            idem_key = job.run.get("idempotency_key") or ""

        from app.artifacts import AttemptArtifacts
        handles = AttemptArtifacts(self.artifact_service, job.run_id, job.node_id,
                                    lambda: cancel_event.is_set() or lease_lost.is_set())
        ctx = MethodContext(
            run_id=job.run_id,
            node_id=job.node_id,
            execution_id=job.execution_id,
            attempt=job.attempts,
            task_id=job.run.get("task_id", ""),
            task_version=job.run.get("task_version", ""),
            trigger_source=job.run.get("trigger_source", ""),
            parent_run_id=job.run.get("parent_run_id"),
            idempotency_key=idem_key,
            timeout=timeout,
            cancel_event=cancel_event,
            secret_resolver=self.secret_service.resolve if self.secret_service is not None else None,
            artifact_reader=(self.artifact_service.read if self.artifact_service is not None else None),
            artifact_storer=self._make_artifact_storer(job),
            node_log_sink=self._make_log_sink(job),
            asset_settings=self.settings,
            open_artifact_reader=handles.reader,
            stage_artifact=handles.stage,
        )
        if job.run.get("response_body_mode") in ("stream","sse"):
            from app.streams import Writer
            from types import SimpleNamespace
            writer = Writer(self.backend.streams, job, cancel_event, ctx.redaction)
            ctx.stream = SimpleNamespace(mode=writer.mode, write=writer.write,
                                         emit=writer.emit, is_cancelled=writer.is_cancelled)
        ctx.redaction.update(redaction)
        ctx.secret_refs.extend(secret_refs)

        async def _call() -> Any:
            if resolved.provider_type == "builtin":
                return await resolved.executor.execute(ctx, resolved_input)
            return await invoke_plugin(self.plugins, resolved.executor, ctx, resolved_input)

        started = time.time()
        try:
            try:
                if resolved.provider_type == "builtin" and (
                    method_id.startswith("core.file_") or method_id in ("core.python_eval", "core.python_exec", "core.shell_exec")
                ):
                    ctx.work_scope = self.backend.db.workdirs.dispatch(job, worker_id)
                raw = await asyncio.wait_for(_call(), timeout=timeout)
            finally:
                if ctx.work_scope:
                    ctx.work_scope.release()
                if ctx.stream:
                    writer.closed = True
                handles.close()
                if ctx.node_log_sink:
                    await ctx.node_log_sink.close()
                job.secret_refs = tuple(sorted({(ref["name"], ref["revision"]) for ref in ctx.secret_refs}))
            result = raw if resolved.provider_type == "plugin" else normalize_method_output(raw)
        except asyncio.TimeoutError:
            cancel_event.set()
            result = MethodResult.timeout(
                f"Method execution timed out after {timeout} seconds",
                [{"node_id": job.node_id, "timeout": timeout}],
            )
        except MethodBusinessError as exc:
            result = MethodResult.business_error(exc.code, exc.message, exc.details)
        except MethodExecutionError as exc:
            result = MethodResult.execution_error(exc.code, exc.message, exc.details)
        except MethodTimeoutError as exc:
            result = MethodResult.timeout(str(exc) or "Method execution timed out")
        except MethodCancelled:
            result = MethodResult.cancelled()
        except MethodSuspension as suspension:
            await self._commit_wait(worker_id, job, lease_lost, suspension)
            return
        except EngineError as exc:
            result = MethodResult.execution_error(exc.code, exc.message, exc.details or [])
        except Exception as exc:  # noqa: BLE001
            result = MethodResult.execution_error(
                METHOD_EXECUTION_ERROR, f"{type(exc).__name__}: {exc}", []
            )
        elapsed_ms = int((time.time() - started) * 1000)

        if lease_lost.is_set():
            logger.warning(
                "discarding result of job %s because its lease was lost", job.job_id
            )
            return

        if result.status == "success":
            output = result.output if result.output is not None else {}
            try:
                json.dumps(output)
            except (TypeError, ValueError) as exc:
                failure = self._build_failure(
                    job, meta, status="execution_error",
                    error=_error_dict(METHOD_OUTPUT_INVALID, f"Method output is not JSON serialisable: {exc}"),
                    allow_retry=False,
                )
                await self._commit_failure(worker_id, job, lease_lost, failure)
                return
            out_errors = validate_schema(meta.get("output_schema") or {}, output)
            if out_errors:
                failure = self._build_failure(
                    job, meta, status="execution_error",
                    error=_error_dict(METHOD_OUTPUT_INVALID, "Method output validation failed",
                                      [{"field": e} for e in out_errors]),
                    allow_retry=False,
                )
                await self._commit_failure(worker_id, job, lease_lost, failure)
                return
            budget = int(self.settings.max_inline_output_bytes)
            try:
                size_bytes = compact_json_bytes(output)
            except (TypeError, ValueError):
                size_bytes = -1
            if size_bytes > budget:
                failure = self._build_failure(
                    job, meta, status="business_error",
                    error=_error_dict(NODE_OUTPUT_TOO_LARGE, "Node output exceeds the inline output budget",
                                      [{"size_bytes": size_bytes, "limit": budget}]),
                    allow_retry=False,
                )
                await self._commit_failure(worker_id, job, lease_lost, failure)
                return
            output = redact_value(output, ctx.redaction)
            try:
                outcome = await self._commit(
                    self.backend.commit_leaf_success, job, worker_id, job.lease_version, output
                )
            except EngineError as exc:
                logger.warning(
                    "commit success rejected for job %s: %s %s",
                    job.job_id, exc.code, exc.message,
                )
                return
            self._log_outcome(worker_id, job, outcome, elapsed_ms=elapsed_ms)
            return

        if result.status not in ("business_error", "execution_error", "timeout", "cancelled"):
            result = MethodResult.execution_error(
                METHOD_EXECUTION_ERROR, f"Unknown method result status '{result.status}'", []
            )
        error = result.error if isinstance(result.error, dict) else _error_dict(
            METHOD_EXECUTION_ERROR, f"Method returned {result.status}", []
        )
        error.setdefault("code", METHOD_EXECUTION_ERROR)
        error.setdefault("message", f"Method returned {result.status}")
        error.setdefault("details", [])
        error = redact_value(error, ctx.redaction)
        if job.node_config.get("method_id") in ("core.python_eval", "core.python_exec", "core.shell_exec"):
            if error["code"] == "SCRIPT_UNAVAILABLE":
                meta = {**meta, "side_effect": False}
            elif error["code"] == "SCRIPT_TIMEOUT":
                result.status = "timeout"
        failure = self._build_failure(job, meta, status=result.status, error=error,
                                      allow_retry=error["code"] != METHOD_OUTPUT_INVALID)
        await self._commit_failure(worker_id, job, lease_lost, failure, elapsed_ms=elapsed_ms)

    async def _commit_failure(self, worker_id: str, job: ClaimedJob, lease_lost: asyncio.Event,
                              failure: FailureInfo, *, elapsed_ms: Optional[int] = None) -> None:
        if lease_lost.is_set():
            logger.warning("discarding failure of job %s because its lease was lost", job.job_id)
            return
        try:
            outcome = await self._commit(
                self.backend.commit_leaf_failure, job, worker_id, job.lease_version, failure
            )
        except EngineError as exc:
            logger.warning(
                "commit failure rejected for job %s: %s %s", job.job_id, exc.code, exc.message
            )
            return
        self._log_outcome(worker_id, job, outcome, elapsed_ms=elapsed_ms)

    async def _commit_wait(self, worker_id: str, job: ClaimedJob, lease_lost: asyncio.Event,
                           suspension: MethodSuspension) -> None:
        if lease_lost.is_set():
            return
        try:
            outcome = await self._commit(
                self.backend.commit_leaf_wait, job, worker_id, job.lease_version,
                suspension.wait_kind, suspension.wait_signal_name, suspension.wait_deadline_at,
                suspension.event_data,
            )
        except EngineError as exc:
            logger.warning("commit wait rejected for job %s: %s %s", job.job_id, exc.code, exc.message)
            return
        self._log_outcome(worker_id, job, outcome)

    async def _commit_interrupt(self, worker_id: str, job: ClaimedJob, lease_lost: asyncio.Event,
                                error_obj: dict) -> None:
        if lease_lost.is_set():
            return
        try:
            outcome = await self._commit(
                self.backend.interrupt_execution, job, worker_id, job.lease_version, error_obj
            )
        except EngineError as exc:
            logger.warning(
                "interrupt rejected for job %s: %s %s", job.job_id, exc.code, exc.message
            )
            return
        self._log_outcome(worker_id, job, outcome)

    def _log_outcome(self, worker_id: str, job: ClaimedJob, outcome: CommitOutcome,
                     *, elapsed_ms: Optional[int] = None) -> None:
        if outcome.status == "lease_lost" or (outcome.error and outcome.error.get("code") == JOB_LEASE_LOST):
            logger.warning(
                "late commit rejected for job %s %s", job.job_id,
                kv({"worker_id": worker_id, "run_id": job.run_id, "node_id": job.node_id,
                    "reason": outcome.detail}),
            )
            return
        if outcome.error and outcome.error.get("code") == NODE_EXECUTION_CONFLICT:
            logger.warning("node execution conflict for job %s", job.job_id)
            return
        fields = {
            "worker_id": worker_id, "run_id": job.run_id, "node_id": job.node_id,
            "execution_id": job.execution_id, "attempt": job.attempts,
            "commit": outcome.status, "node_status": outcome.node_status,
            "run_status": outcome.run_status, "elapsed_ms": elapsed_ms,
        }
        if outcome.detail:
            fields["detail"] = outcome.detail
        logger.info("job processed %s", kv(fields))
