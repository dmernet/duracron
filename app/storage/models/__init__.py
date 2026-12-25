"""SQLAlchemy table definitions for Engine-owned data (spec section 10).

All Engine metadata lives in the Engine SQLite database. Business data created
through `core.db_query` / `core.db_execute` lives in a separate SQLite database
(see app/storage/business.py) so that Engine tables and business tables never
share a schema.
"""
from __future__ import annotations

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

metadata = MetaData()

# ---------------------------------------------------------------------------
# Tasks & versions
# ---------------------------------------------------------------------------
tasks = Table(
    "tasks",
    metadata,
    Column("task_id", String(128), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("description", Text),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)

task_versions = Table(
    "task_versions",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("task_id", String(128), ForeignKey("tasks.task_id"), nullable=False),
    Column("version", String(32), nullable=False),
    Column("status", String(16), nullable=False),  # draft / published / deprecated
    Column("definition_json", Text, nullable=False),
    Column("definition_hash", String(80), nullable=False),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("published_at", Float),
    Column("deprecated_at", Float),
    Column("revision", Integer, nullable=False, default=1, server_default="1"),
    Column("created_by", String(128)),
    Column("updated_by", String(128)),
    Column("bundle_plugin_id", String(128)),
    Column("bundle_plugin_version", String(32)),
    Column("bundle_resource_key", String(255)),
    Column("bundle_source_hash", String(80)),
    UniqueConstraint("task_id", "version", name="uq_task_versions_task_version"),
    Index("ix_task_versions_task_id", "task_id"),
)

task_version_dependencies = Table(
    "task_version_dependencies",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("task_version_id", String(64), ForeignKey("task_versions.id"), nullable=False),
    Column("method_id", String(255), nullable=False),
    Column("method_version", String(32), nullable=False),
    Column("provider_type", String(32), nullable=False),
    Column("provider_id", String(128), nullable=False),
    Column("provider_version", String(32), nullable=False),
    UniqueConstraint(
        "task_version_id", "method_id", "method_version", name="uq_task_version_dependency"
    ),
    Index("ix_tvd_task_version_id", "task_version_id"),
)

# ---------------------------------------------------------------------------
# Runs & execution
# ---------------------------------------------------------------------------
runs = Table(
    "runs",
    metadata,
    Column("run_id", String(64), primary_key=True),
    Column("task_id", String(128), nullable=False),
    Column("task_version", String(32), nullable=False),
    Column("definition_hash", String(80), nullable=False),
    Column("trigger_source", String(16), nullable=False),  # api / webhook / schedule / subflow
    Column("trigger_ref", String(255)),
    Column("status", String(16), nullable=False),
    Column("parent_run_id", String(64)),
    Column("subflow_depth", Integer, nullable=False, default=0),
    Column("input_json", Text),
    Column("output_json", Text),
    Column("error_json", Text),
    Column("dependency_snapshot_json", Text, nullable=False),
    Column("response_committed", Integer, nullable=False, default=0),
    Column("response_source", String(32)),
    Column("response_status_code", Integer),
    Column("response_headers_json", Text),
    Column("response_body_json", Text),
    Column("response_body_mode", Text, nullable=False, server_default="json"),
    Column("response_meta_json", Text),
    Column("response_committed_at", Float),
    Column("idempotency_scope", String(32)),
    Column("idempotency_key", String(255)),
    Column("scheduled_for", Float),
    Column("cancel_requested", Integer, nullable=False, default=0),
    Column("run_timeout_at", Float),
    Column("created_at", Float, nullable=False),
    Column("started_at", Float),
    Column("finished_at", Float),
    Column("updated_at", Float, nullable=False),
    Column("version", Integer, nullable=False, default=0),
    Column("run_kind", String(16), nullable=False, default="production", server_default="production"),
    Column("triggered_by", String(128), nullable=False, default="anonymous", server_default="anonymous"),
    Column("rerun_of", String(64)),
    Index("ix_runs_task_id", "task_id"),
    Index("ix_runs_status", "status"),
    Index("ix_runs_parent_run_id", "parent_run_id"),
    Index("ix_runs_run_kind_status", "run_kind", "status"),
)

node_executions = Table(
    "node_executions",
    metadata,
    Column("execution_id", String(64), primary_key=True),
    Column("run_id", String(64), ForeignKey("runs.run_id"), nullable=False),
    Column("node_id", String(128), nullable=False),
    Column("node_type", String(32), nullable=False),
    Column("scope_key", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("attempt", Integer, nullable=False, default=0),
    Column("token_id", String(64)),
    Column("input_json", Text),
    Column("output_json", Text),
    Column("error_json", Text),
    Column("created_at", Float, nullable=False),
    Column("started_at", Float),
    Column("completed_at", Float),
    Column("secret_refs_json", Text),
    Column("wait_kind", String(16)),
    Column("wait_signal_name", String(128)),
    Column("wait_deadline_at", Float),
    Index("ix_node_executions_run_id", "run_id"),
    Index("ix_node_executions_status_wait_deadline", "status", "wait_deadline_at"),
)

execution_jobs = Table(
    "execution_jobs",
    metadata,
    Column("job_id", String(64), primary_key=True),
    Column("run_id", String(64), ForeignKey("runs.run_id"), nullable=False),
    Column("node_id", String(128), nullable=False),
    Column("execution_id", String(64), ForeignKey("node_executions.execution_id"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False, default=1),
    Column("available_at", Float, nullable=False),
    Column("locked_by", String(128)),
    Column("locked_until", Float),
    Column("lease_version", Integer, nullable=False, default=0),
    Column("requeued_reason", String(32)),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("execution_id", name="uq_execution_jobs_execution_id"),
    Index("ix_execution_jobs_status_available", "status", "available_at"),
    Index("ix_execution_jobs_run_id", "run_id"),
)

execution_checkpoints = Table(
    "execution_checkpoints",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), ForeignKey("runs.run_id"), nullable=False),
    Column("checkpoint_version", Integer, nullable=False),
    Column("execution_state_json", Text, nullable=False),
    Column("created_at", Float, nullable=False),
    UniqueConstraint("run_id", "checkpoint_version", name="uq_checkpoint_run_version"),
    Index("ix_execution_checkpoints_run_id", "run_id"),
)

execution_events = Table(
    "execution_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("node_id", String(128)),
    Column("event_data_json", Text),
    Column("created_at", Float, nullable=False),
    Index("ix_execution_events_run_id", "run_id"),
)

# ---------------------------------------------------------------------------
# Plugins & Method registry
# ---------------------------------------------------------------------------
plugins = Table(
    "plugins",
    metadata,
    Column("plugin_id", String(128), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("description", Text),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)

plugin_versions = Table(
    "plugin_versions",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("plugin_id", String(128), ForeignKey("plugins.plugin_id"), nullable=False),
    Column("version", String(32), nullable=False),
    Column("status", String(16), nullable=False),
    Column("manifest_json", Text, nullable=False),
    Column("install_path", Text),
    Column("cold_path", Text),
    Column("last_error", Text),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("plugin_id", "version", name="uq_plugin_versions_id_version"),
    Index("ix_plugin_versions_plugin_id", "plugin_id"),
)

method_registry = Table(
    "method_registry",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("method_id", String(255), nullable=False),
    Column("version", String(32), nullable=False),
    Column("name", String(255), nullable=False),
    Column("description", Text),
    Column("input_schema_json", Text, nullable=False),
    Column("output_schema_json", Text, nullable=False),
    Column("timeout", Float, nullable=False),
    Column("retry_policy_json", Text, nullable=False),
    Column("idempotency", String(16), nullable=False),
    Column("side_effect", Integer, nullable=False),
    Column("provider_type", String(16), nullable=False),
    Column("provider_id", String(128), nullable=False),
    Column("provider_version", String(32), nullable=False),
    Column("status", String(16), nullable=False),  # available / disabled / deprecated
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("method_id", "version", name="uq_method_registry_id_version"),
    Index("ix_method_registry_provider", "provider_type", "provider_id", "provider_version"),
)

# ---------------------------------------------------------------------------
# Routes, Schedules, Idempotency
# ---------------------------------------------------------------------------
routes = Table(
    "routes",
    metadata,
    Column("route_id", String(64), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("path", String(512), nullable=False),
    Column("http_method", String(16), nullable=False),
    Column("task_id", String(128), nullable=False),
    Column("task_version", String(32), nullable=False),
    Column("enabled", Integer, nullable=False, default=1),
    Column("config_json", Text),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("revision", Integer, nullable=False, default=1, server_default="1"),
    Column("created_by", String(128)),
    Column("updated_by", String(128)),
    Column("bundle_plugin_id", String(128)),
    Column("bundle_plugin_version", String(32)),
    Column("bundle_resource_key", String(255)),
    Column("bundle_source_hash", String(80)),
    UniqueConstraint("path", "http_method", name="uq_routes_path_method"),
)

schedules = Table(
    "schedules",
    metadata,
    Column("schedule_id", String(64), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("cron_expression", String(128), nullable=False),
    Column("timezone", String(64), nullable=False),
    Column("task_id", String(128), nullable=False),
    Column("task_version", String(32), nullable=False),
    Column("input_json", Text),
    Column("enabled", Integer, nullable=False, default=1),
    Column("misfire_policy", String(16), nullable=False, default="skip"),
    Column("overlap_policy", String(16), nullable=False, default="skip"),
    Column("last_fire_at", Float),
    Column("next_fire_at", Float),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("revision", Integer, nullable=False, default=1, server_default="1"),
    Column("created_by", String(128)),
    Column("updated_by", String(128)),
    Column("bundle_plugin_id", String(128)),
    Column("bundle_plugin_version", String(32)),
    Column("bundle_resource_key", String(255)),
    Column("bundle_source_hash", String(80)),
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("scope", String(32), nullable=False),
    Column("key", String(255), nullable=False),
    Column("request_hash", String(80), nullable=False),
    Column("run_id", String(64)),
    Column("response_status_code", Integer),
    Column("response_headers_json", Text),
    Column("response_body_json", Text),
    Column("response_body_mode", Text, nullable=False, server_default="json"),
    Column("response_meta_json", Text),
    Column("created_at", Float, nullable=False),
    UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),
)

# ---------------------------------------------------------------------------
# Document 05: management audit trail
# ---------------------------------------------------------------------------
management_audit = Table(
    "management_audit",
    metadata,
    Column("audit_id", Integer, primary_key=True, autoincrement=True),
    Column("actor", String(128), nullable=False),
    Column("request_id", String(128)),
    Column("action", String(64), nullable=False),
    Column("resource_type", String(32)),
    Column("resource_id", String(255)),
    Column("resource_version", String(32)),
    Column("outcome", String(16), nullable=False),
    Column("detail_json", Text),
    Column("created_at", Float, nullable=False),
    Index("ix_management_audit_action_created", "action", "created_at"),
    Index("ix_management_audit_resource", "resource_type", "resource_id"),
)

# ---------------------------------------------------------------------------
# Document 06: secrets
# ---------------------------------------------------------------------------
secrets = Table(
    "secrets",
    metadata,
    Column("name", String(128), primary_key=True),
    Column("description", Text),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column("key_source", String(8), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("created_by", String(128)),
    Column("updated_by", String(128)),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("last_used_at", Float),
)

# ---------------------------------------------------------------------------
# Document 07: artifacts
# ---------------------------------------------------------------------------
artifacts = Table(
    "artifacts",
    metadata,
    Column("artifact_id", String(64), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("content_type", String(255), nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("storage_relpath", String(255), nullable=False),
    Column("run_id", String(64)),
    Column("node_id", String(128)),
    Column("expires_at", Float, nullable=False),
    Column("created_by", String(128)),
    Column("created_at", Float, nullable=False),
    Index("ix_artifacts_run_id", "run_id"),
    Index("ix_artifacts_expires_at", "expires_at"),
)

# ---------------------------------------------------------------------------
# Document 08: node logs
# ---------------------------------------------------------------------------
node_logs = Table(
    "node_logs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), nullable=False),
    Column("execution_id", String(64), nullable=False),
    Column("node_id", String(128), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("level", String(8), nullable=False),
    Column("message", String(8192), nullable=False),
    Column("created_at", Float, nullable=False),
    Index("ix_node_logs_run_id_id", "run_id", "id"),
    UniqueConstraint("execution_id", "seq", name="uq_node_logs_execution_seq"),
)

# ---------------------------------------------------------------------------
# Document 10: runtime flags & scheduler events
# ---------------------------------------------------------------------------
runtime_flags = Table(
    "runtime_flags",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("value_json", Text, nullable=False),
    Column("updated_by", String(128)),
    Column("updated_at", Float, nullable=False),
)

scheduler_events = Table(
    "scheduler_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("schedule_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("detail_json", Text),
    Column("created_at", Float, nullable=False),
    Index("ix_scheduler_events_schedule_id_id", "schedule_id", "id"),
)

# ---------------------------------------------------------------------------
# Document 13: event subscriptions & notification deliveries
# ---------------------------------------------------------------------------
event_subscriptions = Table(
    "event_subscriptions",
    metadata,
    Column("subscription_id", String(64), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("url", String(2048), nullable=False),
    Column("secret_name", String(128)),
    Column("event_types_json", Text, nullable=False),
    Column("enabled", Integer, nullable=False, default=1),
    Column("revision", Integer, nullable=False),
    Column("created_by", String(128)),
    Column("updated_by", String(128)),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)

notification_deliveries = Table(
    "notification_deliveries",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("delivery_id", String(64), nullable=False, unique=True),
    Column("subscription_id", String(64), nullable=False),
    Column("event_id", Integer, nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("available_at", Float, nullable=False),
    Column("last_status_code", Integer),
    Column("last_error", String(1024)),
    Column("created_at", Float, nullable=False),
    Column("delivered_at", Float),
    UniqueConstraint("subscription_id", "event_id", name="uq_delivery_sub_event"),
    Index("ix_deliveries_status_available", "status", "available_at"),
    Index("ix_deliveries_sub_id", "subscription_id", "id"),
)

# ---------------------------------------------------------------------------
# Document 14: run signals
# ---------------------------------------------------------------------------
run_signals = Table(
    "run_signals",
    metadata,
    Column("signal_id", String(128), primary_key=True),
    Column("run_id", String(64), primary_key=True),
    Column("signal_name", String(128), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("payload_hash", String(80), nullable=False),
    Column("state", String(16), nullable=False),
    Column("node_execution_id", String(64)),
    Column("received_at", Float, nullable=False),
    Column("delivered_at", Float),
    Index("ix_run_signals_run_state", "run_id", "state"),
)

# ---------------------------------------------------------------------------
# Document 16: bundle imports
# ---------------------------------------------------------------------------
bundle_imports = Table(
    "bundle_imports",
    metadata,
    Column("import_id", String(64), primary_key=True),
    Column("plugin_id", String(128), nullable=False),
    Column("plugin_version", String(32), nullable=False),
    Column("actor", String(128)),
    Column("request_id", String(128)),
    Column("summary_json", Text, nullable=False),
    Column("created_at", Float, nullable=False),
    Index("ix_bundle_imports_plugin_version_created", "plugin_id", "plugin_version", "created_at"),
)

# ---------------------------------------------------------------------------
# Debug console test runner history
# ---------------------------------------------------------------------------
debug_test_runs = Table(
    "debug_test_runs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), nullable=False, unique=True),
    Column("test_id", String(512), nullable=False),
    Column("file_path", String(512)),
    Column("test_name", String(255)),
    Column("status", String(16), nullable=False),
    Column("duration_ms", Float),
    Column("output_text", Text),
    Column("started_at", Float, nullable=False),
    Column("finished_at", Float),
    Column("triggered_by", String(128)),
    Index("ix_debug_test_runs_test_id", "test_id"),
)

# Partial unique indexes: one owned row per (bundle_plugin_id, bundle_resource_key)
Index(
    "uq_task_versions_bundle_key",
    task_versions.c.bundle_plugin_id,
    task_versions.c.bundle_resource_key,
    unique=True,
    sqlite_where=text("bundle_plugin_id IS NOT NULL"),
)
Index(
    "uq_routes_bundle_key",
    routes.c.bundle_plugin_id,
    routes.c.bundle_resource_key,
    unique=True,
    sqlite_where=text("bundle_plugin_id IS NOT NULL"),
)
Index(
    "uq_schedules_bundle_key",
    schedules.c.bundle_plugin_id,
    schedules.c.bundle_resource_key,
    unique=True,
    sqlite_where=text("bundle_plugin_id IS NOT NULL"),
)


stream_sessions = Table(
    "stream_sessions", metadata,
    Column("stream_id", Text, primary_key=True),
    Column("run_id", Text, nullable=False, unique=True),
    Column("route_id", Text, nullable=False),
    Column("mode", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("options_json", Text, nullable=False),
    Column("owner_epoch", Text, nullable=False),
    Column("opened_at", Float, nullable=False),
    Column("last_data_at", Float, nullable=False),
    Column("closed_at", Float),
    Column("expires_at", Float, index=True),
    Column("last_seq", Integer, nullable=False, server_default="0"),
    Column("byte_count", Integer, nullable=False, server_default="0"),
    Column("event_count", Integer, nullable=False, server_default="0"),
    Column("error_code", Text),
    Column("resume_token_hash", Text),
    Column("payload_purged_at", Float),
)
stream_events = Table(
    "stream_events", metadata,
    Column("stream_id", Text, ForeignKey("stream_sessions.stream_id", ondelete="CASCADE"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("event_name", Text, nullable=False),
    Column("data_json", Text, nullable=False),
    Column("wire_bytes", Integer, nullable=False),
    Column("created_at", Float, nullable=False),
)

bundle_plans = Table("bundle_plans", metadata,
    Column("plan_id", Text, primary_key=True), Column("plugin_id", Text), Column("plugin_version", Text),
    Column("actor", Text), Column("options_json", Text), Column("snapshot_json", Text), Column("expires_at", Float))
bundle_operations = Table("bundle_operations", metadata,
    Column("operation_id", Text, primary_key=True), Column("plan_id", Text, unique=True),
    Column("phase", Text), Column("snapshot_json", Text), Column("actor", Text),
    Column("created_at", Float), Column("updated_at", Float), Column("failure_code", Text))
business_schema_owners = Table("business_schema_owners", metadata,
    Column("plugin_id", Text, primary_key=True), Column("schema_key", Text, primary_key=True),
    Column("table_name", Text, unique=True), Column("revision", Integer), Column("physical_hash", Text))
business_migrations = Table("business_migrations", metadata,
    Column("plugin_id", Text, primary_key=True), Column("schema_key", Text, primary_key=True),
    Column("from_revision", Integer, primary_key=True), Column("to_revision", Integer),
    Column("digest", Text), Column("operation_id", Text))

run_definitions = Table(
    "run_definitions", metadata,
    Column("run_id", String(64), ForeignKey("runs.run_id", ondelete="CASCADE"), primary_key=True),
    Column("definition_json", Text, nullable=False),
    Column("definition_hash", Text, nullable=False),
    Column("revision", Integer, nullable=False),
)

stream_budget = Table(
    "stream_budget", metadata,
    Column("id", Integer, primary_key=True),
    Column("retained", Integer, nullable=False),
)
artifact_unlinks = Table(
    "artifact_unlinks", metadata,
    Column("artifact_id", Text, primary_key=True),
    Column("created_at", Float, nullable=False),
)
log_usage = Table(
    "log_usage", metadata,
    Column("execution_id", Text, primary_key=True),
    Column("run_id", Text, nullable=False, index=True),
    Column("used", Integer, nullable=False),
    Column("last_seq", Integer, nullable=False),
    Column("truncated", Integer, nullable=False),
)
review_indexes = (
    Index("ix_runs_kind_page", runs.c.run_kind, runs.c.created_at, runs.c.run_id),
    Index("ix_runs_page", runs.c.created_at, runs.c.run_id),
    Index("ix_runs_retention", runs.c.finished_at, runs.c.run_id,
          sqlite_where=text("status IN ('success','failed','cancelled')")),
    Index("ix_stream_purge", stream_sessions.c.expires_at, stream_sessions.c.stream_id,
          sqlite_where=text("payload_purged_at IS NULL AND state!='OPEN'")),
    Index("ix_stream_live", stream_sessions.c.state, stream_sessions.c.mode),
)


def initialize_stream_budget(conn):
    conn.exec_driver_sql(
        "INSERT INTO stream_budget(id, retained) SELECT 1, coalesce(sum(wire_bytes),0)"
        " FROM stream_events WHERE true ON CONFLICT(id) DO UPDATE SET retained=excluded.retained")
    for operation, delta in (("INSERT", "+NEW.wire_bytes"), ("DELETE", "-OLD.wire_bytes")):
        conn.exec_driver_sql(
            f"CREATE TRIGGER IF NOT EXISTS stream_bytes_{operation} AFTER {operation} ON stream_events"
            f" BEGIN UPDATE stream_budget SET retained=retained{delta} WHERE id=1; END")

package_moves = Table(
    "package_moves", metadata,
    Column("operation_id", Text, primary_key=True),
    Column("source", Text, nullable=False),
    Column("destination", Text, nullable=False),
    Column("identity", Text, nullable=False),
    Column("hashes_json", Text, nullable=False),
    Column("manifest_digest", Text, nullable=False, server_default=""),
    Column("committed", Integer, nullable=False, server_default="0"),
)
