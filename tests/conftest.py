"""Pytest fixtures for the DuraCron test-suite."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from typing import Any, Callable, Optional

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# IMPORTANT: point app.main's module-level ``app = create_app()`` at a throwaway
# directory BEFORE importing app.main in any test module.  Individual tests
# always build their own Engine/Settings with tmp_path, so this default app is
# never used.
_SESSION_TMP = tempfile.mkdtemp(prefix="duracron_pytest_")
os.environ.setdefault("ENGINE_DATA_DIR", os.path.join(_SESSION_TMP, "default_data"))
os.environ.setdefault("ENGINE_PLUGIN_DIR", os.path.join(_SESSION_TMP, "default_plugins"))
os.environ["ENGINE_ADMIN_TOKEN"] = ""
os.environ.setdefault("ENGINE_LOG_LEVEL", "WARNING")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.engine import Engine  # noqa: E402
from app.main import create_app  # noqa: E402


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    shutil.rmtree(_SESSION_TMP, ignore_errors=True)


def build_settings(root: str, **overrides: Any) -> Settings:
    """Create isolated Settings rooted at *root* (a tmp_path)."""
    data_dir = os.path.join(root, "data")
    plugin_dir = os.path.join(root, "plugins")
    db_path = os.path.join(data_dir, "engine.db").replace("\\", "/")
    s = Settings(
        data_dir=data_dir,
        plugin_dir=plugin_dir,
        database_url="sqlite:///" + db_path,
        worker_poll_interval=0.02,
        scheduler_interval=3600.0,
        recovery_interval_seconds=3600.0,
        heartbeat_seconds=0.2,
        lease_seconds=2.0,
        response_timeout_seconds=1.0,
        worker_count=2,
        log_level="WARNING",
        admin_token="",
    )
    for k, v in overrides.items():
        setattr(s, k, v)
    s.__post_init__()
    return s


@pytest.fixture
def settings_factory(tmp_path):
    counter = {"n": 0}

    def _make(**overrides: Any) -> Settings:
        counter["n"] += 1
        root = os.path.join(str(tmp_path), f"inst{counter['n']}")
        os.makedirs(root, exist_ok=True)
        return build_settings(root, **overrides)

    return _make


@pytest.fixture
def settings(settings_factory) -> Settings:
    return settings_factory()


@pytest.fixture
def engine(settings: Settings) -> Engine:
    eng = Engine(settings)
    yield eng
    try:
        eng.db.dispose()
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture
def app(engine: Engine, settings: Settings):
    return create_app(settings=settings, engine=engine)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def api(client):
    """Alias fixture with a convenient accessor: ``api.client`` and ``api.engine``."""
    class _Api:
        def __init__(self, c, e):
            self.client = c
            self.engine = e

    return _Api(client, client.app.state.engine)
