"""Retain accepted draft definitions for the lifetime of their Runs."""
from alembic import op
from sqlalchemy import text
from app.storage.models import run_definitions

revision = "0006_run_definitions"
down_revision = "0005_business_plans"


def upgrade():
    run_definitions.create(op.get_bind(), checkfirst=True)


def downgrade():
    if op.get_bind().scalar(text("SELECT 1 FROM run_definitions LIMIT 1")):
        raise RuntimeError("Preserve pinned draft definitions")
    run_definitions.drop(op.get_bind(), checkfirst=True)
