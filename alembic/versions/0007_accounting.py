"""Stream accounting, log limits, artifact cleanup and ordered selection."""
from alembic import op
from sqlalchemy import inspect, text
from app.storage.models import (
    artifact_unlinks, initialize_stream_budget, log_usage, review_indexes, stream_budget,
)

revision = "0007_accounting"
down_revision = "0006_run_definitions"


def upgrade():
    conn = op.get_bind()
    if "scheduled_for" not in {c["name"] for c in inspect(conn).get_columns("runs")}:
        conn.exec_driver_sql("ALTER TABLE runs ADD COLUMN scheduled_for FLOAT")
    if "payload_purged_at" not in {c["name"] for c in inspect(conn).get_columns("stream_sessions")}:
        conn.exec_driver_sql("ALTER TABLE stream_sessions ADD COLUMN payload_purged_at FLOAT")
    for table in (stream_budget, log_usage, artifact_unlinks):
        table.create(conn, checkfirst=True)
    for index in review_indexes:
        index.create(conn, checkfirst=True)
    initialize_stream_budget(conn)


def downgrade():
    conn = op.get_bind()
    if conn.scalar(text("SELECT 1 FROM artifact_unlinks LIMIT 1")):
        raise RuntimeError("Drain pending artifact unlinks first")
    for operation in ("INSERT", "DELETE"):
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS stream_bytes_{operation}")
    for index in review_indexes:
        index.drop(conn, checkfirst=True)
    for table in (stream_budget, log_usage, artifact_unlinks):
        table.drop(conn, checkfirst=True)
    op.drop_column("runs", "scheduled_for")
    op.drop_column("stream_sessions", "payload_purged_at")
