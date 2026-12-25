"""Durable stream metadata and SSE frames."""

from alembic import op
from sqlalchemy import text
from app.storage.models import stream_events, stream_sessions

revision = "0004_streams"
down_revision = "0003_response_modes"


def upgrade():
    for table in (stream_sessions, stream_events):
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    if op.get_bind().scalar(text("SELECT 1 FROM stream_sessions LIMIT 1")):
        raise RuntimeError("Stream descriptors require this schema")
    for table in (stream_events, stream_sessions):
        table.drop(op.get_bind(), checkfirst=True)
