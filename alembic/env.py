"""Alembic environment for DuraCron.

The database URL is resolved in this order:
1. ``-x url=...`` command line override (rarely needed)
2. ``ENGINE_DATABASE_URL`` environment variable
3. ``Settings.from_env().database_url`` (defaults to ``<data_dir>/engine.db``)
"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# Make the project root importable when alembic is invoked from anywhere.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import Settings  # noqa: E402
from app.storage.models import metadata  # noqa: E402

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = metadata


def _database_url() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    from app.storage.sqlite.urls import sqlite_path_from_url
    url = x_args.get("url", os.environ.get("ENGINE_DATABASE_URL"))
    if url is None:
        url = Settings.from_env().database_url
    sqlite_path_from_url(url)
    # A CLI override is the migration target only. Never write Engine tables to
    # the explicitly configured business file, even during a standalone upgrade.
    Settings(database_url=url, business_database_url=os.environ.get("ENGINE_BUSINESS_DATABASE_URL", ""))
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
