"""Engine composition root: wires storage, registry, plugins, backend, services."""
from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from typing import Optional

from sqlalchemy import text

from app.core.config import Settings
from app.core.logging import get_logger, kv, setup_logging
from app.core.utils import now_ts, ts_to_iso
from app.artifacts import ArtifactService
from app.bundles import BundleService
from app.execution.builtin.backend import BuiltinExecutionBackend
from app.execution.builtin.recovery import RecoveryService
from app.execution.builtin.worker import WorkerPool
from app.methods.builtin import build_builtin_methods
from app.methods.registry import MethodRegistry
from app.notifications import NotificationService
from app.observability import NodeLogService
from app.plugins.manager import PluginManager
from app.routes.service import RouteService
from app.runs.service import RunService
from app.scheduler.service import ScheduleService
from app.secrets import SecretService
from app.backends import BackendFactories
from app.storage.sqlite import inspector
from app.task_engine.service import TaskService
from app.testing import TestRunner

logger = get_logger("engine")


class Engine:
    def __init__(self, settings: Optional[Settings] = None, *,
                 factories: BackendFactories | None = None, clock=time.time) -> None:
        self.settings = settings or Settings.from_env()
        self.settings.validate_backends()
        self.clock = clock
        self.inspector = inspector
        self._closed = False
        self._resources = ExitStack()
        try:
            self._compose(factories or BackendFactories())
        except BaseException:
            self._resources.close()
            raise

    def _track(self, resource):
        close = getattr(resource, "dispose", None) or getattr(resource, "close", None)
        if close:
            def cleanup():
                try:
                    close()
                except Exception:
                    logger.exception("backend cleanup failed")
            self._resources.callback(cleanup)
        return resource

    def _compose(self, factories):
        setup_logging(self.settings.log_level)
        self.settings.ensure_dirs()
        self.db = self._track(factories.database(self.settings.database_url))
        self.db.create_all()  # idempotent schema check (alembic migrations are additive)
        from app.core.workdirs import Workdirs
        self.db.workdirs = self._track(Workdirs(self.settings, self.db))
        self.business = self._track(factories.business(self.settings.business_database_url))
        if hasattr(self.business, "plan_temp_bytes"):
            self.business.plan_temp_bytes = self.settings.business_plan_temp_bytes
        self.rate_limit = self._track(factories.rate_limit())
        self.registry = MethodRegistry(self.db)
        self.registry.register_builtins(
            build_builtin_methods(self.business, http_timeout=self.settings.http_timeout_seconds,
                                  settings=self.settings)
        )
        self.plugin_backend = self._track(factories.plugins())
        self.plugin_manager = PluginManager(self.db, self.settings, self.registry, self.plugin_backend)
        self.secret_service = SecretService(self.db, self.settings)
        self.artifact_service = ArtifactService(self.db, self.settings)
        self.artifact_service.ensure_dir()
        self.log_service = NodeLogService(self.db, self.settings)
        self.notification_service = NotificationService(self.db, self.settings, self.secret_service)
        self.backend = BuiltinExecutionBackend(self.db, self.settings, self.registry)
        self.backend.notifier = self.notification_service.create_deliveries_tx
        self.task_service = TaskService(
            self.db, self.settings, self.registry,
            secret_service=self.secret_service, artifact_service=self.artifact_service,
        )
        self.run_service = RunService(
            self.db, self.settings, self.registry, self.backend, self.task_service
        )
        self.route_service = RouteService(self.db, self.settings, self.task_service)
        self.schedule_service = ScheduleService(
            self.db, self.settings, self.backend, self.task_service, self.run_service
        )
        self.bundle_service = BundleService(
            self.db, self.settings, self.plugin_manager, self.task_service,
            self.route_service, self.schedule_service, self.registry,
        )
        from app.bundle_plans import PlanCoordinator
        self.bundle_service.plans = PlanCoordinator(self.bundle_service, self.business)
        self.test_runner = TestRunner(self.db, self.settings)
        self.worker_pool = WorkerPool(self.backend, self.settings, self.registry,
                                      secret_service=self.secret_service,
                                      artifact_service=self.artifact_service,
                                      log_service=self.log_service, plugins=self.plugin_backend)
        self.recovery = RecoveryService(self.backend, self.settings)
        self.started = False
        self._maintenance_task = None
        self._maintenance = {
            name: {"last_success_at": None, "last_failure_at": None, "failures": 0,
                   "running": False, "last_duration_ms": None, "last_error_type": None}
            for name in ("streams", "artifacts", "retention", "deliveries")
        }

    # ------------------------------------------------------------------
    async def startup(self) -> None:
        if self.started:
            return
        if self._closed:
            raise RuntimeError("Engine is closed")
        try:
            await self._startup()
        except BaseException:
            await self.shutdown()
            raise

    async def _startup(self):
        logger.info("starting DuraCron %s", kv(self.settings.public_summary()))
        if not self.settings.admin_token:
            logger.warning(
                "ENGINE_ADMIN_TOKEN is not configured: management APIs (/tasks /runs /plugins /methods"
                " /routes /schedules) are unprotected. Use only in trusted internal networks or tests."
            )
        self.settings.ensure_dirs()
        # 0) verify the secret store decrypts with the configured key (fail before serving)
        await asyncio.to_thread(self.secret_service.startup_verify)
        # 1) load enabled plugins (failures are recorded per plugin and never block startup)
        await asyncio.to_thread(self.plugin_manager.moves.reconcile)
        await asyncio.to_thread(self.plugin_manager.load_enabled_plugins)
        # 2) startup recovery before workers start claiming jobs
        await asyncio.to_thread(self.bundle_service.plans.recover)
        await asyncio.to_thread(self.backend.streams.sweep)
        await asyncio.to_thread(self.recovery.run_once)
        await asyncio.to_thread(self.db.workdirs.sweep)
        # 3) workers, periodic recovery, scheduler
        await self.worker_pool.start()
        self.backend.started = True
        await self.recovery.start()
        await self.schedule_service.start()
        self._maintenance_task = asyncio.create_task(self._maintenance_loop(), name="maintenance")
        self.started = True
        logger.info("DuraCron started %s", kv({"workers": self.worker_pool.worker_ids}))

    async def _maintenance_loop(self) -> None:
        from functools import partial
        from app.stats import run_retention

        async def periodic(name, interval, callback):
            loop = asyncio.get_running_loop()
            state = self._maintenance[name]
            period = max(0.05, float(interval))
            next_at = loop.time() + period
            while True:
                delay = next_at - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                # Advance past missed periods instead of bursting overlapping passes.
                now = loop.time()
                while next_at <= now:
                    next_at += period
                state["running"] = True
                started = time.monotonic()
                if name == "streams":
                    await asyncio.to_thread(self.db.workdirs.maintain)
                work = loop.run_in_executor(None, callback)
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    # Do not dispose storage while a maintenance thread is using it.
                    await asyncio.gather(work, return_exceptions=True)
                    raise
                except Exception as exc:  # noqa: BLE001
                    state["failures"] += 1
                    state["last_failure_at"] = now_ts()
                    state["last_error_type"] = type(exc).__name__
                    logger.exception("maintenance failed: %s", name)
                else:
                    state["last_success_at"] = now_ts()
                    state["last_error_type"] = None
                finally:
                    state["running"] = False
                    state["last_duration_ms"] = round((time.monotonic() - started) * 1000, 3)

        async with asyncio.TaskGroup() as group:
            group.create_task(periodic("streams", 1, self.backend.streams.sweep))
            group.create_task(periodic("artifacts", self.settings.artifact_sweep_interval_seconds,
                                       self.artifact_service.sweep))
            group.create_task(periodic("retention", self.settings.retention_sweep_interval_seconds,
                                       partial(run_retention, self.db, self.settings, self.artifact_service)))
            group.create_task(periodic("deliveries", 1, self.notification_service.deliver_due))

    def maintenance_status(self) -> dict:
        """Per-operation maintenance state and delivery backlog signals (no payloads)."""
        now = now_ts()
        tasks = {}
        for name, state in self._maintenance.items():
            tasks[name] = {
                "running": bool(state["running"]),
                "failures": int(state["failures"] or 0),
                "last_success_at": ts_to_iso(state["last_success_at"]),
                "last_failure_at": ts_to_iso(state["last_failure_at"]),
                "last_duration_ms": state["last_duration_ms"],
                "last_error_type": state["last_error_type"],
            }
        oldest_due_age = None
        active_claims = 0
        try:
            with self.db.read() as conn:
                row = conn.execute(text(
                    "SELECT min(CASE WHEN available_at <= :now THEN available_at END),"
                    " coalesce(sum(CASE WHEN attempts > 0 AND available_at > :now THEN 1 ELSE 0 END), 0)"
                    " FROM notification_deliveries WHERE status IN ('pending','failed')"
                ), {"now": now}).first()
            if row is not None:
                if row[0] is not None:
                    oldest_due_age = round(max(0.0, now - float(row[0])), 3)
                active_claims = int(row[1] or 0)
        except Exception:  # noqa: BLE001
            logger.exception("maintenance status query failed")
        return {
            "tasks": tasks,
            "oldest_due_age_seconds": oldest_due_age,
            "active_claims": active_claims,
        }

    async def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        logger.info("shutting down DuraCron")
        self.notification_service.stopping.set()
        if self.started:
            await self.backend.streams.drain()
        try:
            if self._maintenance_task is not None:
                self._maintenance_task.cancel()
                await asyncio.gather(self._maintenance_task, return_exceptions=True)
        except Exception:  # noqa: BLE001
            logger.exception("error stopping maintenance")
        try:
            await self.schedule_service.stop()
        except Exception:  # noqa: BLE001
            logger.exception("error stopping scheduler")
        try:
            await self.recovery.stop()
        except Exception:  # noqa: BLE001
            logger.exception("error stopping recovery service")
        try:
            await self.worker_pool.stop(grace=5.0)
        except Exception:  # noqa: BLE001
            logger.exception("error stopping workers")
        self.backend.started = False
        self.started = False
        try:
            await self.plugin_backend.shutdown()
        except Exception:
            logger.exception("error stopping plugin backend")
        finally:
            self._resources.close()
        logger.info("DuraCron stopped")

    # ------------------------------------------------------------------
    def readiness(self) -> tuple[bool, dict]:
        checks = {
            "database": False,
            "plugin_dir": False,
            "workers": False,
            "started": self.started,
        }
        try:
            checks["database"] = self.db.ping()
        except Exception:  # noqa: BLE001
            checks["database"] = False
        try:
            import os
            checks["plugin_dir"] = os.path.isdir(self.settings.plugin_dir)
        except Exception:  # noqa: BLE001
            checks["plugin_dir"] = False
        checks["workers"] = bool(self.worker_pool.started and self.worker_pool.any_alive())
        return all(checks.values()), checks
