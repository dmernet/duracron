"""CORS support (ENGINE_CORS_ORIGINS) for browser-based local debug tools."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.engine import Engine
from app.main import create_app


def _client(settings_factory, **overrides) -> TestClient:
    settings = settings_factory(**overrides)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    return TestClient(app)


def test_cors_disabled_by_default(settings_factory):
    with _client(settings_factory) as c:
        resp = c.get("/healthz", headers={"Origin": "http://localhost:3000"})
        assert resp.status_code == 200
        assert "access-control-allow-origin" not in {k.lower() for k in resp.headers}


def test_cors_wildcard_allows_null_origin_and_preflight(settings_factory):
    with _client(settings_factory, cors_origins="*") as c:
        resp = c.get("/healthz", headers={"Origin": "null"})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == "*"

        pre = c.options(
            "/tasks",
            headers={
                "Origin": "null",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
            },
        )
        assert pre.status_code == 200
        assert pre.headers.get("access-control-allow-origin") == "*"
        allow_headers = (pre.headers.get("access-control-allow-headers") or "").lower()
        assert "authorization" in allow_headers or allow_headers == "*"
        allow_methods = pre.headers.get("access-control-allow-methods") or ""
        assert "POST" in allow_methods or allow_methods == "*"


def test_cors_specific_origin_allowlist(settings_factory):
    with _client(settings_factory, cors_origins="http://localhost:5173, null") as c:
        ok = c.get("/healthz", headers={"Origin": "http://localhost:5173"})
        assert ok.status_code == 200
        assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"

        denied = c.get("/healthz", headers={"Origin": "http://evil.example"})
        assert denied.status_code == 200
        assert "access-control-allow-origin" not in {k.lower() for k in denied.headers}


def test_cors_origin_env_parsing(monkeypatch):
    monkeypatch.setenv("ENGINE_CORS_ORIGINS", "*")
    assert Settings.from_env().cors_origins == "*"
    monkeypatch.setenv("ENGINE_CORS_ORIGINS", "null, http://localhost:5173")
    assert Settings.from_env().cors_origins == "null, http://localhost:5173"
