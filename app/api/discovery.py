"""Public service identity and authenticated instance discovery."""
from fastapi import APIRouter

from app import __version__
from app.api.common import ok
from app.core.config import ENGINE_API_VERSION
from app.task_engine.parser import NODE_TYPES, VALID_TRIGGER_TYPES

router = APIRouter(tags=["discovery"])
API_VERSION = "1"
PREFIX = "/api/v" + API_VERSION
SUMMARY = "A headless workflow engine for durable tasks, webhooks and cron schedules."
LINKS = {
    "api": PREFIX, "metadata": PREFIX + "/meta", "documentation": "/docs",
    "reference": "/redoc", "openapi": "/openapi.json",
    "health": "/healthz", "readiness": "/readyz",
}
RESOURCES = {
    "tasks": "/tasks", "validate_task": "/tasks/validate", "runs": "/runs",
    "methods": "/methods", "functions": "/functions", "plugins": "/plugins",
    "routes": "/routes", "schedules": "/schedules", "subscriptions": "/event-subscriptions",
    "events": "/events", "artifacts": "/artifacts", "secrets": "/secrets",
    "queue": "/queue", "audit": "/audit", "stats": "/stats",
}


@router.get("/", summary="Identify the service and locate its API documentation")
@router.get(PREFIX, summary="Locate the versioned API and instance metadata")
async def service_info():
    return ok({
        "name": "DuraCron", "description": SUMMARY, "version": __version__,
        "api_version": API_VERSION, "links": LINKS,
    })


def instance_metadata(settings):
    links = {key: PREFIX + path for key, path in RESOURCES.items()}
    if settings.developer_tools:
        links["inspect_task"] = PREFIX + "/developer-tools/inspect"
    if settings.debug_db_api:
        links["database_tables"] = "/debug/db/tables"
    if settings.metrics_enabled:
        links["metrics"] = "/metrics"
    return {
        "name": "DuraCron", "api_version": API_VERSION, "engine_version": __version__,
        "engine_api_version": ENGINE_API_VERSION,
        "features": {
            "tasks": True, "webhooks": True, "schedules": True, "subscriptions": True,
            "plugins": True, "functions": True, "secrets": True, "node_logs": True,
            "sse": True, "signals": True, "artifacts": True, "notifications": True,
            "developer_tools": settings.developer_tools, "metrics": settings.metrics_enabled,
            "debug_database": settings.debug_db_api,
        },
        "discovery": links, "node_types": sorted(NODE_TYPES),
        "trigger_types": sorted(VALID_TRIGGER_TYPES),
    }
