"""Initial DuraCron schema.

Creates every Engine metadata table defined in ``app.storage.models``:
tasks, task_versions, task_version_dependencies, runs, node_executions,
execution_jobs, execution_checkpoints, execution_events, plugins,
plugin_versions, method_registry, routes, schedules, idempotency_keys.

Revision ID: 0001_initial
Revises:
Create Date: 2026-01-01 00:00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from app.storage.models import metadata

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    metadata.drop_all(bind=bind, checkfirst=True)
