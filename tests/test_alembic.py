"""Alembic migration smoke test: upgrade head creates the full schema and matches metadata."""

from __future__ import annotations

import os

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from app.storage.models import metadata

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _alembic_config() -> Config:
    cfg = Config(os.path.join(BASE_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BASE_DIR, "alembic"))
    return cfg


def test_alembic_upgrade_head_matches_metadata_and_downgrade(tmp_path, monkeypatch):
    db_path = tmp_path / "alembic_engine.db"
    url = "sqlite:///" + db_path.as_posix()
    monkeypatch.setenv("ENGINE_DATABASE_URL", url)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)

    expected_tables = set(metadata.tables.keys())
    assert len(expected_tables) == 36

    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert expected_tables <= tables, sorted(expected_tables - tables)
        assert "alembic_version" in tables
        for name in sorted(expected_tables):
            expected_cols = {c.name for c in metadata.tables[name].columns}
            actual_cols = {c["name"] for c in insp.get_columns(name)}
            assert actual_cols == expected_cols, (name, expected_cols ^ actual_cols)
        with engine.connect() as conn:
            ctx = MigrationContext.configure(conn)
            assert ctx.get_current_revision() == "0008_package_moves"
        script = ScriptDirectory.from_config(cfg)
        assert script.get_current_head() == "0008_package_moves"
        # there is exactly one head
        assert len(script.get_heads()) == 1

        # upgrading again is a no-op
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert MigrationContext.configure(conn).get_current_revision() == "0008_package_moves"

        # downgrade to base removes application tables
        command.downgrade(cfg, "base")
        insp2 = inspect(engine)
        remaining = set(insp2.get_table_names())
        assert not (expected_tables & remaining)
        # and can be re-applied
        command.upgrade(cfg, "head")
        assert expected_tables <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_cached_response(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "legacy.db").as_posix()
    monkeypatch.setenv("ENGINE_DATABASE_URL", url)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    # 0001 creates current metadata. Downgrade to reproduce the actual legacy columns.
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0002_supplements_05_18")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""INSERT INTO idempotency_keys
                (id,scope,key,request_hash,response_status_code,response_body_json,created_at)
                VALUES ('old','route','one','hash',200,'{"ok": true}',1)""")
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT response_body_mode,response_body_json FROM idempotency_keys"
            ).one() == ("json", '{"ok": true}')
    finally:
        engine.dispose()
