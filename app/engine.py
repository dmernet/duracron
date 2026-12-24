"""Engine composition root: wires storage, registry, plugins, backend, services."""
from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from typing import Optional

from app.core.config import Settings
from app.core.logging import get_logger, kv, setup_logging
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
        self.business = self._track(factories.business(self.settings.business_database_url))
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
        self.test_runner = TestRunner(self.db, self.settings)
        self.worker_pool = WorkerPool(self.backend, self.settings, self.registry,
                                      secret_service=self.secret_service,
                                      artifact_service=self.artifact_service,
                                      log_service=self.log_service, plugins=self.plugin_backend)
        self.recovery = RecoveryService(self.backend, self.settings)
        self.started = False
        self._maintenance_task = None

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
        await asyncio.to_thread(self.plugin_manager.load_enabled_plugins)
        # 2) startup recovery before workers start claiming jobs
        await asyncio.to_thread(self.recovery.run_once)
        # 3) workers, periodic recovery, scheduler
        await self.worker_pool.start()
        self.backend.started = True
        await self.recovery.start()
        await self.schedule_service.start()
        self._maintenance_task = asyncio.create_task(self._maintenance_loop(), name="maintenance")
        self.started = True
        logger.info("DuraCron started %s", kv({"workers": self.worker_pool.worker_ids}))

    async def _maintenance_loop(self) -> None:
        sweep_interval = max(1.0, float(self.settings.artifact_sweep_interval_seconds))
        retention_interval = max(1.0, float(self.settings.retention_sweep_interval_seconds))
        deliver_interval = 1.0
        import time as _time
        last_sweep = _time.time()
        last_retention = _time.time()
        last_deliver = _time.time()
        while True:
            try:
                await asyncio.sleep(1.0)
                now = _time.time()
                if now - last_sweep >= sweep_interval:
                    last_sweep = now
                    await asyncio.to_thread(self.artifact_service.sweep)
                if now - last_retention >= retention_interval:
                    last_retention = now
                    from app.stats import run_retention
                    await asyncio.to_thread(run_retention, self.db, self.settings, self.artifact_service)
                if now - last_deliver >= deliver_interval:
                    last_deliver = now
                    await asyncio.to_thread(self.notification_service.deliver_due)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("maintenance sweep failed")

    async def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        logger.info("shutting down DuraCron")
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
