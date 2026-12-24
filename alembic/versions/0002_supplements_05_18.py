"""Additive schema changes for supplements 05-18.

Adds columns to existing tables and creates the new tables introduced by
documents 05 through 18 plus the debug test-runner history table.

The upgrade is idempotent (safe to run against a database whose tables already
include these columns, e.g. one created by ``create_all`` on the full metadata)
by checking column/table existence with the SQLAlchemy inspector first.

Revision ID: 0002_supplements_05_18
Revises: 0001_initial
Create Date: 2026-12-20
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.storage.models import metadata

revision: str = "0002_supplements_05_18"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, column-name, column-spec) for columns added to existing tables.
_ADDED_COLUMNS = [
    ("task_versions", "revision", sa.Column("revision", sa.Integer(), nullable=False, server_default="1")),
    ("task_versions", "created_by", sa.Column("created_by", sa.String(128))),
    ("task_versions", "updated_by", sa.Column("updated_by", sa.String(128))),
    ("task_versions", "bundle_plugin_id", sa.Column("bundle_plugin_id", sa.String(128))),
    ("task_versions", "bundle_plugin_version", sa.Column("bundle_plugin_version", sa.String(32))),
    ("task_versions", "bundle_resource_key", sa.Column("bundle_resource_key", sa.String(255))),
    ("task_versions", "bundle_source_hash", sa.Column("bundle_source_hash", sa.String(80))),
    ("routes", "revision", sa.Column("revision", sa.Integer(), nullable=False, server_default="1")),
    ("routes", "created_by", sa.Column("created_by", sa.String(128))),
    ("routes", "updated_by", sa.Column("updated_by", sa.String(128))),
    ("routes", "bundle_plugin_id", sa.Column("bundle_plugin_id", sa.String(128))),
    ("routes", "bundle_plugin_version", sa.Column("bundle_plugin_version", sa.String(32))),
    ("routes", "bundle_resource_key", sa.Column("bundle_resource_key", sa.String(255))),
    ("routes", "bundle_source_hash", sa.Column("bundle_source_hash", sa.String(80))),
    ("schedules", "revision", sa.Column("revision", sa.Integer(), nullable=False, server_default="1")),
    ("schedules", "created_by", sa.Column("created_by", sa.String(128))),
    ("schedules", "updated_by", sa.Column("updated_by", sa.String(128))),
    ("schedules", "bundle_plugin_id", sa.Column("bundle_plugin_id", sa.String(128))),
    ("schedules", "bundle_plugin_version", sa.Column("bundle_plugin_version", sa.String(32))),
    ("schedules", "bundle_resource_key", sa.Column("bundle_resource_key", sa.String(255))),
    ("schedules", "bundle_source_hash", sa.Column("bundle_source_hash", sa.String(80))),
    ("node_executions", "secret_refs_json", sa.Column("secret_refs_json", sa.Text())),
    ("node_executions", "wait_kind", sa.Column("wait_kind", sa.String(16))),
    ("node_executions", "wait_signal_name", sa.Column("wait_signal_name", sa.String(128))),
    ("node_executions", "wait_deadline_at", sa.Column("wait_deadline_at", sa.Float())),
    ("runs", "run_kind", sa.Column("run_kind", sa.String(16), nullable=False, server_default="production")),
    ("runs", "triggered_by", sa.Column("triggered_by", sa.String(128), nullable=False, server_default="anonymous")),
    ("runs", "rerun_of", sa.Column("rerun_of", sa.String(64))),
]

_NEW_TABLES = [
    "management_audit",
    "secrets",
    "artifacts",
    "node_logs",
    "runtime_flags",
    "scheduler_events",
    "event_subscriptions",
    "notification_deliveries",
    "run_signals",
    "bundle_imports",
    "debug_test_runs",
]


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table, col_name, col in _ADDED_COLUMNS:
        existing = {c["name"] for c in inspector.get_columns(table)}
        if col_name not in existing:
            op.add_column(table, col)
    existing_tables = set(inspector.get_table_names())
    new_table_objs = [metadata.tables[name] for name in _NEW_TABLES if name not in existing_tables]
    if new_table_objs:
        metadata.create_all(bind=bind, tables=new_table_objs, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    # Drop only the tables added by this revision. Column additions to core
    # tables are reversed by ``0001_initial.downgrade`` (which drops the full
    # metadata, including every supplement table and column).
    for name in reversed(_NEW_TABLES):
        if name in existing_tables:
            op.drop_table(name)
