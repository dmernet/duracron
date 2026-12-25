"""Transactional bundle planning and ownership."""

from alembic import op
from sqlalchemy import text
from app.storage.models import bundle_plans, bundle_operations, business_schema_owners, business_migrations

revision = "0005_business_plans"
down_revision = "0004_streams"
tables = (bundle_plans, bundle_operations, business_schema_owners, business_migrations)


def upgrade():
    for table in tables:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    if op.get_bind().scalar(text("SELECT 1 FROM bundle_operations LIMIT 1")):
        raise RuntimeError("Preserve business receipts and ownership")
    for table in reversed(tables):
        table.drop(op.get_bind(), checkfirst=True)
