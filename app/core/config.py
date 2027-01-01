"""Engine configuration (environment-driven, see spec section 15)."""
from __future__ import annotations

from types import MappingProxyType
from collections.abc import Mapping
import re
import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from app.storage.sqlite.urls import sqlite_path_from_url, validate_files

ENGINE_API_VERSION = "1.0"


def _env_str(name: str, default: str) -> str:
    val = os.environ.get(name)
    return default if val is None or val == "" else val


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return float(val)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _env_json(name: str, default: Any) -> Any:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return json.loads(val)
    except (ValueError, TypeError):
        return default


def _strict_int(name: str, default: int, minimum: int = 1, maximum: int = 2**31 - 1) -> int:
    """Parse an integer env var; invalid or out-of-range values fail startup."""
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        parsed = int(val)
    except ValueError:
        raise ValueError(f"{name} must be an integer (got {val!r})")
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum} (got {parsed})")
    return parsed


def _strict_bool(name: str, default: bool) -> bool:
    """Parse a boolean env var; invalid strings fail startup."""
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    v = val.strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean (got {val!r})")


def _default_data_dir() -> str:
    env = os.environ.get("ENGINE_DATA_DIR")
    if env:
        return env
    # Inside the container /app exists; locally fall back to ./data so that
    # the engine can also be started outside Docker without extra env vars.
    if os.path.isdir("/app"):
        return "/app/data"
    return str(Path.cwd() / "data")


DEFAULT_RESPONSE_BODY = {"success": True, "data": {}, "error": None}
DEFAULT_ERROR_BODY = {
    "success": False,
    "data": None,
    "error": {"code": "RUN_FAILED", "message": "Task execution failed", "details": []},
}
DEFAULT_TIMEOUT_BODY = {
    "success": False,
    "data": None,
    "error": {
        "code": "RESPONSE_TIMEOUT",
        "message": "Task did not reach response node in time",
        "details": [],
    },
}


STREAM_DEFAULTS = MappingProxyType(
    dict(
        stream_max_active=32,
        stream_max_subscribers=64,
        stream_max_chunk_bytes=65536,
        stream_raw_queue_bytes=262144,
        stream_send_timeout_seconds=10,
        stream_idle_seconds=60,
        stream_max_seconds=600,
        stream_max_bytes=16777216,
        sse_heartbeat_seconds=15,
        sse_max_events=10000,
        sse_retention_seconds=900,
        sse_store_max_bytes=268435456,
    )
)


def _stream_limits():
    values = {}
    for key, default in STREAM_DEFAULTS.items():
        name = "ENGINE_" + key.upper()
        raw = os.environ.get(name, str(default))
        if not re.fullmatch("[0-9]+", raw):
            raise ValueError(f"{name} requires an unsigned decimal integer")
        try:
            values[key] = int(raw, 10)
        except ValueError as exc:
            raise ValueError(f"Invalid {name}") from exc
    return values


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8000
    database_url: str = "sqlite:////app/data/engine.db"
    data_dir: str = "/app/data"
    plugin_dir: str = "/app/plugins"
    business_database_url: str = ""
    max_concurrent_runs: int = 10
    default_timeout: int = 300
    http_timeout_seconds: float = 30.0
    response_text_max_bytes: int = 1048576
    response_binary_max_bytes: int = 1048576
    asset_base_url: str = ""
    asset_active_content: bool = False
    public_base_url: str = ""
    redirect_origins_json: str = "[]"
    response_timeout_seconds: float = 10.0
    max_plugin_zip_bytes: int = 52428800
    worker_count: int = 2
    checkpoint_keep: int = 2
    checkpoint_compress_bytes: int = 16384
    lease_seconds: float = 30.0
    heartbeat_seconds: float = 10.0
    recovery_interval_seconds: float = 15.0
    max_loop_iterations: int = 1000
    max_subflow_depth: int = 10
    admin_token: str = ""
    default_response_status: int = 200
    default_error_status: int = 500
    default_timeout_status: int = 504
    default_response_body: dict = field(default_factory=lambda: dict(DEFAULT_RESPONSE_BODY))
    default_error_body: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_ERROR_BODY)))
    default_timeout_body: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_TIMEOUT_BODY)))
    reload_uninstalled_for_recovery: bool = False
    cors_origins: str = ""
    debug_db_api: bool = False
    debug_db_write: bool = False
    log_level: str = "INFO"

    # --- implementation tuning (not part of the frozen spec, safe defaults) ---
    default_max_nodes_executed: int = 1000
    worker_poll_interval: float = 0.05
    scheduler_interval: float = 0.2
    schedule_misfire_grace_seconds: float = 2.0
    max_zip_uncompressed_bytes: int = 200 * 1024 * 1024
    max_zip_entries: int = 2000

    # --- document 05: management API v1 foundation ---
    require_if_match: bool = False

    # --- document 06: secrets ---
    secret_key: str = ""

    # --- document 07: artifacts & inline budgets ---
    max_inline_output_bytes: int = 1048576
    artifact_max_bytes: int = 52428800
    artifact_ttl_seconds: int = 604800
    artifact_sweep_interval_seconds: int = 600

    # --- document 08: observability ---
    node_log_max_bytes: int = 262144
    event_sse_keepalive_seconds: int = 15

    # --- document 10: concurrency / queue / scheduler control ---
    max_concurrent_test_runs: int = 2

    # --- document 11: run operations ---
    node_test_timeout_seconds: int = 10

    # --- document 12: webhook security ---
    route_rate_limit_per_minute: int = 0

    # --- document 13: event subscriptions ---
    notification_timeout_seconds: int = 10
    notification_max_attempts: int = 5
    notification_claim_seconds: int = 60

    # --- document 14: durable waits / signals ---
    max_delay_seconds: int = 2592000
    default_signal_timeout_seconds: int = 86400
    max_signal_timeout_seconds: int = 2592000

    # --- document 15: stats / metrics / retention ---
    metrics_enabled: bool = True
    metrics_public: bool = False
    run_retention_days: int = 0
    retention_sweep_interval_seconds: int = 3600

    # --- document 16: capability bundles ----------------------------------------
    business_plan_temp_bytes: int = 64 * 1024 * 1024

    # --- document 17: script methods & work directories ---
    enable_script_methods: bool = False
    script_timeout_seconds: int = 300
    script_output_max_bytes: int = 262144
    script_workdir: str = ""
    stream_limits: Mapping[str,int] = field(default_factory=dict)
    script_env_allowlist: str = "PATH,LANG,TZ"
    python_executable: str = ""

    plugin_execution_backend: str = "inprocess"
    rate_limit_backend: str = "inmemory"
    developer_tools: bool = True

    def validate_backends(self) -> None:
        for field, expected in (("plugin_execution_backend", "inprocess"), ("rate_limit_backend", "inmemory")):
            value = getattr(self, field)
            if not isinstance(value, str) or value.strip().lower() != expected:
                raise ValueError(f"ENGINE_{field.upper()} must be {expected}")
            setattr(self, field, expected)
        validate_files(self.database_url, self.business_database_url)

    def __post_init__(self) -> None:
        limits = {**STREAM_DEFAULTS, **self.stream_limits}
        for key, value in limits.items():
            if key not in STREAM_DEFAULTS or type(value) is not int or value <= 0:
                raise ValueError(f"Invalid ENGINE_{key.upper()}")
        if limits["stream_raw_queue_bytes"] < limits["stream_max_chunk_bytes"]:
            raise ValueError("ENGINE_STREAM_RAW_QUEUE_BYTES must cover ENGINE_STREAM_MAX_CHUNK_BYTES")
        if (
            not limits["sse_heartbeat_seconds"]
            < limits["stream_idle_seconds"]
            <= limits["stream_max_seconds"]
        ):
            raise ValueError(
                "Require ENGINE_SSE_HEARTBEAT_SECONDS < ENGINE_STREAM_IDLE_SECONDS <= ENGINE_STREAM_MAX_SECONDS"
            )
        self.stream_limits = MappingProxyType(limits)
        from app.assets import origin
        public, assets = origin(self.public_base_url), origin(self.asset_base_url)
        if self.asset_active_content and (not public or not assets or public == assets):
            raise ValueError("Active assets require a separate static origin")
        if min(self.response_text_max_bytes, self.response_binary_max_bytes) <= 0:
            raise ValueError("Response limits must be positive")
        self.data_dir = str(Path(self.data_dir))
        self.plugin_dir = str(Path(self.plugin_dir))
        if not self.business_database_url:
            db_path = Path(sqlite_path_from_url(self.database_url))
            self.business_database_url = "sqlite:///" + str(db_path.parent / "business.db").replace("\\", "/")
        self.validate_backends()
        if not self.script_workdir:
            self.script_workdir = str(Path(self.data_dir) / "work")
        # document 14 cross-field validation
        if self.default_signal_timeout_seconds > self.max_signal_timeout_seconds:
            raise ValueError(
                "ENGINE_DEFAULT_SIGNAL_TIMEOUT_SECONDS must not exceed ENGINE_MAX_SIGNAL_TIMEOUT_SECONDS"
            )

    @property
    def artifacts_dir(self) -> str:
        return str(Path(self.data_dir) / "artifacts")

    @property
    def secret_key_file(self) -> str:
        return str(Path(self.data_dir) / "secret.key")

    @property
    def business_db_path(self) -> str:
        return sqlite_path_from_url(self.business_database_url, "ENGINE_BUSINESS_DATABASE_URL")

    @property
    def engine_db_path(self) -> str:
        return sqlite_path_from_url(self.database_url)

    def ensure_dirs(self) -> None:
        from .workdirs import prepare
        prepare(self)
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.plugin_dir).mkdir(parents=True, exist_ok=True)
        Path(self.engine_db_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.business_db_path).parent.mkdir(parents=True, exist_ok=True)

    def with_overrides(self, **kwargs: Any) -> "Settings":
        new = replace(self, **kwargs)
        new.__post_init__()
        return new

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = _default_data_dir()
        default_db = "sqlite:///" + str(Path(data_dir) / "engine.db").replace("\\", "/")
        default_plugin_dir = os.environ.get("ENGINE_PLUGIN_DIR") or (
            "/app/plugins" if os.path.isdir("/app") else str(Path.cwd() / "plugins")
        )
        s = cls(
            stream_limits=_stream_limits(),
            host=_env_str("ENGINE_HOST", "0.0.0.0"),
            port=_env_int("ENGINE_PORT", 8000),
            database_url=os.environ.get("ENGINE_DATABASE_URL", default_db),
            plugin_execution_backend=os.environ.get("ENGINE_PLUGIN_EXECUTION_BACKEND", "inprocess"),
            rate_limit_backend=os.environ.get("ENGINE_RATE_LIMIT_BACKEND", "inmemory"),
            data_dir=data_dir,
            plugin_dir=default_plugin_dir,
            business_database_url=_env_str("ENGINE_BUSINESS_DATABASE_URL", ""),
            max_concurrent_runs=_env_int("ENGINE_MAX_CONCURRENT_RUNS", 10),
            default_timeout=_env_int("ENGINE_DEFAULT_TIMEOUT", 300),
            http_timeout_seconds=_env_float("ENGINE_HTTP_TIMEOUT_SECONDS", 30.0),
            response_text_max_bytes=_env_int("ENGINE_RESPONSE_TEXT_MAX_BYTES", 1048576),
            response_binary_max_bytes=_env_int("ENGINE_RESPONSE_BINARY_MAX_BYTES", 1048576),
            asset_base_url=_env_str("ENGINE_ASSET_BASE_URL", ""),
            asset_active_content=_env_bool("ENGINE_ASSET_ACTIVE_CONTENT", False),
            public_base_url=_env_str("ENGINE_PUBLIC_BASE_URL", ""),
            redirect_origins_json=_env_str("ENGINE_REDIRECT_ORIGINS_JSON", "[]"),
            response_timeout_seconds=_env_float("ENGINE_RESPONSE_TIMEOUT_SECONDS", 10.0),
            max_plugin_zip_bytes=_env_int("ENGINE_MAX_PLUGIN_ZIP_BYTES", 52428800),
            worker_count=_env_int("ENGINE_WORKER_COUNT", 2),
            checkpoint_keep=max(0, _env_int("ENGINE_CHECKPOINT_KEEP", 2)),
            checkpoint_compress_bytes=max(0, _env_int("ENGINE_CHECKPOINT_COMPRESS_BYTES", 16384)),
            lease_seconds=_env_float("ENGINE_LEASE_SECONDS", 30.0),
            heartbeat_seconds=_env_float("ENGINE_HEARTBEAT_SECONDS", 10.0),
            recovery_interval_seconds=_env_float("ENGINE_RECOVERY_INTERVAL_SECONDS", 15.0),
            max_loop_iterations=_env_int("ENGINE_MAX_LOOP_ITERATIONS", 1000),
            max_subflow_depth=_env_int("ENGINE_MAX_SUBFLOW_DEPTH", 10),
            admin_token=_env_str("ENGINE_ADMIN_TOKEN", ""),
            default_response_status=_env_int("ENGINE_DEFAULT_RESPONSE_STATUS", 200),
            default_error_status=_env_int("ENGINE_DEFAULT_ERROR_STATUS", 500),
            default_timeout_status=_env_int("ENGINE_DEFAULT_TIMEOUT_STATUS", 504),
            default_response_body=_env_json("ENGINE_DEFAULT_RESPONSE_BODY", dict(DEFAULT_RESPONSE_BODY)),
            default_error_body=_env_json("ENGINE_DEFAULT_ERROR_BODY", json.loads(json.dumps(DEFAULT_ERROR_BODY))),
            default_timeout_body=_env_json("ENGINE_DEFAULT_TIMEOUT_BODY", json.loads(json.dumps(DEFAULT_TIMEOUT_BODY))),
            reload_uninstalled_for_recovery=_env_bool("ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY", False),
            cors_origins=_env_str("ENGINE_CORS_ORIGINS", ""),
            debug_db_write=_env_bool("ENGINE_DEBUG_DB_WRITE", False),
            debug_db_api=_env_bool("ENGINE_DEBUG_DB_API", False),
            log_level=_env_str("ENGINE_LOG_LEVEL", "INFO"),
            # --- supplements 05-18 ---
            require_if_match=_strict_bool("ENGINE_REQUIRE_IF_MATCH", False),
            secret_key=_env_str("ENGINE_SECRET_KEY", ""),
            max_inline_output_bytes=_strict_int("ENGINE_MAX_INLINE_OUTPUT_BYTES", 1048576, 1),
            artifact_max_bytes=_strict_int("ENGINE_ARTIFACT_MAX_BYTES", 52428800, 1),
            artifact_ttl_seconds=_strict_int("ENGINE_ARTIFACT_TTL_SECONDS", 604800, 1),
            artifact_sweep_interval_seconds=_strict_int("ENGINE_ARTIFACT_SWEEP_INTERVAL_SECONDS", 600, 1),
            node_log_max_bytes=_strict_int("ENGINE_NODE_LOG_MAX_BYTES", 262144, 1),
            event_sse_keepalive_seconds=_strict_int("ENGINE_EVENT_SSE_KEEPALIVE_SECONDS", 15, 1, 300),
            max_concurrent_test_runs=_strict_int("ENGINE_MAX_CONCURRENT_TEST_RUNS", 2, 1),
            node_test_timeout_seconds=_strict_int("ENGINE_NODE_TEST_TIMEOUT_SECONDS", 10, 1, 60),
            route_rate_limit_per_minute=_strict_int("ENGINE_ROUTE_RATE_LIMIT_PER_MINUTE", 0, 0, 100000),
            notification_timeout_seconds=_strict_int("ENGINE_NOTIFICATION_TIMEOUT_SECONDS", 10, 1),
            notification_max_attempts=_strict_int("ENGINE_NOTIFICATION_MAX_ATTEMPTS", 5, 1),
            notification_claim_seconds=_strict_int("ENGINE_NOTIFICATION_CLAIM_SECONDS", 60, 1),
            max_delay_seconds=_strict_int("ENGINE_MAX_DELAY_SECONDS", 2592000, 1, 31536000),
            default_signal_timeout_seconds=_strict_int("ENGINE_DEFAULT_SIGNAL_TIMEOUT_SECONDS", 86400, 1, 31536000),
            max_signal_timeout_seconds=_strict_int("ENGINE_MAX_SIGNAL_TIMEOUT_SECONDS", 2592000, 1, 31536000),
            developer_tools=_strict_bool("ENGINE_DEVELOPER_TOOLS", True),
            metrics_enabled=_strict_bool("ENGINE_METRICS_ENABLED", True),
            metrics_public=_strict_bool("ENGINE_METRICS_PUBLIC", False),
            run_retention_days=_strict_int("ENGINE_RUN_RETENTION_DAYS", 0, 0),
            retention_sweep_interval_seconds=_strict_int("ENGINE_RETENTION_SWEEP_INTERVAL_SECONDS", 3600, 1),
            enable_script_methods=_strict_bool("ENGINE_ENABLE_SCRIPT_METHODS", False),
            script_timeout_seconds=_strict_int("ENGINE_SCRIPT_TIMEOUT_SECONDS", 300, 1, 3600),
            script_output_max_bytes=_strict_int("ENGINE_SCRIPT_OUTPUT_MAX_BYTES", 262144, 1024, 16777216),
            script_workdir=_env_str("ENGINE_SCRIPT_WORKDIR", ""),
            script_env_allowlist=_env_str("ENGINE_SCRIPT_ENV_ALLOWLIST", "PATH,LANG,TZ"),
            python_executable=_env_str("ENGINE_PYTHON_EXECUTABLE", ""),
            business_plan_temp_bytes=_strict_int("ENGINE_BUSINESS_PLAN_TEMP_BYTES", 64 * 1024 * 1024, 0),
        )
        return s

    def public_summary(self) -> dict:
        """Non-sensitive configuration summary for startup logging."""
        return {
            "host": self.host,
            "port": self.port,
            "plugin_execution_backend": self.plugin_execution_backend,
            "rate_limit_backend": self.rate_limit_backend,
            "data_dir": self.data_dir,
            "plugin_dir": self.plugin_dir,
            "max_concurrent_runs": self.max_concurrent_runs,
            "default_timeout": self.default_timeout,
            "http_timeout_seconds": self.http_timeout_seconds,
            "response_timeout_seconds": self.response_timeout_seconds,
            "max_plugin_zip_bytes": self.max_plugin_zip_bytes,
            "worker_count": self.worker_count,
            "checkpoint_keep": self.checkpoint_keep,
            "checkpoint_compress_bytes": self.checkpoint_compress_bytes,
            "lease_seconds": self.lease_seconds,
            "heartbeat_seconds": self.heartbeat_seconds,
            "recovery_interval_seconds": self.recovery_interval_seconds,
            "max_loop_iterations": self.max_loop_iterations,
            "max_subflow_depth": self.max_subflow_depth,
            "admin_token_configured": bool(self.admin_token),
            "reload_uninstalled_for_recovery": self.reload_uninstalled_for_recovery,
            "cors_origins": self.cors_origins,
            "debug_db_api": self.debug_db_api,
            "log_level": self.log_level,
            "require_if_match": self.require_if_match,
            "metrics_enabled": self.metrics_enabled,
            "metrics_public": self.metrics_public,
            "enable_script_methods": self.enable_script_methods,
            "run_retention_days": self.run_retention_days,
        }
