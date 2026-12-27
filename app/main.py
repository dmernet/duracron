"""FastAPI application entry point for DuraCron."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, Request

from app.api import artifacts_api, bundles_api, debug, examples_api, introspection_api, legacy, management, notifications_api, observability_api, run_ops_api, runtime_api, secrets_api, signals_api, stats_api, testing_api, v1, webhooks
from app.api.common import ok, register_exception_handlers
from app.api.middleware import ManagementMiddleware
from app.core.config import Settings
from app.core.errors import UNAVAILABLE, EngineError
from app.core.logging import get_logger, kv
from app.engine import Engine

logger = get_logger("app")

DESCRIPTION = """
DuraCron — a single-instance, durable Task execution engine.

* Constrained workflow Task definitions (IF / CASE / for_each loop / parallel-join / subflow / response / end)
* Global Method Registry with built-in methods and dynamic Python plugins
* Durable Runs, Node Executions, Jobs, Checkpoints and Events in SQLite (WAL)
* Built-in Execution Backend: job queue, worker pool, leases + fencing tokens, recovery
* Webhook Routes (early HTTP response decoupled from background Run execution)
* Cron Schedules with misfire / overlap policies and idempotency keys

All management endpoints under `/tasks`, `/runs`, `/plugins`, `/methods`, `/routes`,
`/schedules` require `Authorization: Bearer <ENGINE_ADMIN_TOKEN>` when the token is configured.
Webhook endpoints `/webhooks/{route_path}` do not require the admin token.
"""

TAGS_METADATA = [
    {"name": "tasks", "description": "Task definitions, drafts, publishing and execution."},
    {"name": "runs", "description": "Run queries, node executions, cancellation and resume."},
    {"name": "methods", "description": "Global Method Registry queries."},
    {"name": "plugins", "description": "Python plugin upload and lifecycle (version-specific)."},
    {"name": "routes", "description": "Webhook route management."},
    {"name": "schedules", "description": "Cron schedule management."},
    {"name": "webhooks", "description": "Public webhook trigger endpoint (no admin token)."},
    {"name": "debug", "description": "Optional read-only database inspection endpoints (ENGINE_DEBUG_DB_API=true)."},
    {"name": "health", "description": "Liveness and readiness probes."},
]


def create_app(settings: Optional[Settings] = None, engine: Optional[Engine] = None) -> FastAPI:
    settings = settings or (engine.settings if engine is not None else Settings.from_env())
    engine_obj = engine or Engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app.state.engine.startup()
        try:
            yield
        finally:
            await app.state.engine.shutdown()

    app = FastAPI(
        title="DuraCron",
        version="current",
        description=DESCRIPTION,
        openapi_tags=TAGS_METADATA,
        lifespan=lifespan,
    )
    app.state.engine = engine_obj
    register_exception_handlers(app)
    app.add_middleware(ManagementMiddleware)

    # Optional browser CORS support (disabled by default). Intended for local
    # debugging tools opened from file:// (Origin: null) or other origins.
    cors_origins = [o.strip() for o in (settings.cors_origins or "").split(",") if o.strip()]
    if cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-DuraCron-Stream-ID","X-DuraCron-Resume-Token","X-DuraCron-Stream-Mode"] if "*" not in cors_origins else [],
            max_age=600,
        )

    @app.get("/healthz", tags=["health"], summary="Process liveness probe")
    async def healthz(request: Request) -> Any:
        return ok({"status": "ok", "service": "duracron"})

    @app.get("/readyz", tags=["health"], summary="Readiness probe (DB, plugin dir, workers)")
    async def readyz(request: Request) -> Any:
        eng: Engine = request.app.state.engine
        ready, checks = await _to_thread(eng.readiness)
        maintenance = await _to_thread(eng.maintenance_status)
        if not ready:
            raise EngineError(UNAVAILABLE, "Engine is not ready", details=[checks])
        return ok({"status": "ready", "checks": checks, "maintenance": maintenance})

    app.include_router(management.router)
    app.include_router(management.router, prefix="/api/v1")
    app.include_router(legacy.router)
    app.include_router(v1.router, prefix="/api/v1")
    app.include_router(secrets_api.router, prefix="/api/v1")
    app.include_router(artifacts_api.router, prefix="/api/v1")
    app.include_router(observability_api.router, prefix="/api/v1")
    app.include_router(introspection_api.router, prefix="/api/v1")
    app.include_router(runtime_api.router, prefix="/api/v1")
    app.include_router(run_ops_api.router, prefix="/api/v1")
    app.include_router(notifications_api.router, prefix="/api/v1")
    app.include_router(signals_api.router, prefix="/api/v1")
    app.include_router(stats_api.router, prefix="/api/v1")
    app.include_router(stats_api.metrics_router)
    app.include_router(bundles_api.router, prefix="/api/v1")
    app.include_router(testing_api.router, prefix="/api/v1")
    app.include_router(examples_api.router, prefix="/api/v1")
    app.include_router(debug.router)
    from app.assets import router as asset_router
    app.include_router(asset_router)
    app.include_router(webhooks.router)
    return app


async def _to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


app = create_app()
