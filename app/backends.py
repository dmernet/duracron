"""Explicit provider factories and side-effect-free container preflight."""
from dataclasses import dataclass
from typing import Callable

from app.core.config import Settings
from app.plugins.backend import PluginExecutionBackend
from app.plugins.inprocess import InProcessBackend
from app.rate_limit import InMemoryRateLimitBackend, RateLimitBackend
from app.storage.business import BusinessDataAccess, SqliteBusinessAdapter
from app.storage.database import DatabaseBackend, SQLiteDatabaseBackend
from app.storage.sqlite.urls import sqlite_path_from_url


def build_business_access(url: str) -> BusinessDataAccess:
    return SqliteBusinessAdapter(sqlite_path_from_url(url, "ENGINE_BUSINESS_DATABASE_URL"))


@dataclass(frozen=True)
class BackendFactories:
    database: Callable[[str], DatabaseBackend] = SQLiteDatabaseBackend
    business: Callable[[str], BusinessDataAccess] = build_business_access
    plugins: Callable[[], PluginExecutionBackend] = InProcessBackend
    rate_limit: Callable[[], RateLimitBackend] = InMemoryRateLimitBackend


if __name__ == "__main__":
    Settings.from_env().validate_backends()
