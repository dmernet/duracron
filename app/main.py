"""FastAPI application entry point for DuraCron."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, Request

from app import __version__
from app.api import discovery
from app.api.contracts import install_openapi
from app.api import artifacts_api, bundles_api, debug, introspection_api, legacy, management, notifications_api, observability_api, run_ops_api, runtime_api, secrets_api, signals_api, stats_api, testing_api, v1, webhooks
from app.api.common import ok, register_exception_handlers
from app.api.middleware import ManagementMiddleware
from app.core.config import Settings
from app.core.errors import UNAVAILABLE, EngineError
from app.core.logging import get_logger, kv
from app.engine import Engine

logger = get_logger("app")

DESCRIPTION = discovery.SUMMARY + """

1. Read `GET /api/v1/meta` for enabled features and resource links.
2. Discover built-in and plugin methods at `/api/v1/methods` and expressions at `/api/v1/functions`.
3. Validate a Task definition, create a draft, then publish that version before binding triggers.
4. Start a Run via API, webhook or schedule. Inspect progress and node results under `/api/v1/runs`.

Management endpoints use HTTP Bearer authentication when an admin token is configured.
Webhook authentication is configured per route. The schemas below describe request shapes.
Use task validation to check graph rules and installed dependencies.
"""

TAGS_METADATA = [
    {"name": "discovery", "description": "Service identity, documentation and live capabilities."},
    {"name": "tasks", "description": "Task definitions, drafts, publishing and execution."},
    {"name": "runs", "description": "Run queries, node executions, cancellation and resume."},
    {"name": "methods", "description": "Global Method Registry queries."},
    {"name": "plugins", "description": "Python plugin upload and lifecycle (version-specific)."},
    {"name": "routes", "description": "Webhook route management."},
    {"name": "schedules", "description": "Cron schedule management."},
    {"name": "webhooks", "description": "Public webhook trigger endpoint (no admin token)."},
    {"name": "debug", "description": "Optional database inspection and separately enabled business database edits."},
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
        version=__version__,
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

    app.include_router(discovery.router)
    app.include_router(management.router, include_in_schema=False)
    app.include_router(management.router, prefix=discovery.PREFIX)
    app.include_router(legacy.router, include_in_schema=False)
    app.include_router(v1.router, prefix=discovery.PREFIX)
    app.include_router(secrets_api.router, prefix=discovery.PREFIX)
    app.include_router(artifacts_api.router, prefix=discovery.PREFIX)
    app.include_router(observability_api.router, prefix=discovery.PREFIX)
    app.include_router(introspection_api.router, prefix=discovery.PREFIX)
    app.include_router(runtime_api.router, prefix=discovery.PREFIX)
    app.include_router(run_ops_api.router, prefix=discovery.PREFIX)
    app.include_router(notifications_api.router, prefix=discovery.PREFIX)
    app.include_router(signals_api.router, prefix=discovery.PREFIX)
    app.include_router(stats_api.router, prefix=discovery.PREFIX)
    app.include_router(stats_api.metrics_router)
    app.include_router(bundles_api.router, prefix=discovery.PREFIX)
    app.include_router(testing_api.router, prefix=discovery.PREFIX)
    if settings.developer_tools:
        from app.developer_tools.api import router as developer_router
        app.include_router(developer_router, prefix="/api/v1/developer-tools")
    app.include_router(debug.router)
    from app.assets import router as asset_router
    app.include_router(asset_router)
    app.include_router(webhooks.router)
    install_openapi(app, settings)
    return app


async def _to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


app = create_app()
