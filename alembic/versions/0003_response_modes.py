"""Versioned HTTP response descriptors."""

from alembic import op
import sqlalchemy as sa

revision = "0003_response_modes"
down_revision = "0002_supplements_05_18"
tables = ("runs", "idempotency_keys")


def upgrade():
    for table in tables:
        names = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}
        if "response_body_mode" not in names:
            op.add_column(
                table, sa.Column("response_body_mode", sa.Text, nullable=False, server_default="json")
            )
        if "response_meta_json" not in names:
            op.add_column(table, sa.Column("response_meta_json", sa.Text))


def downgrade():
    for table in tables:
        if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {table} WHERE response_body_mode <> 'json' LIMIT 1")):
            raise RuntimeError("Cannot drop non-JSON response descriptors")
    for table in tables:
        op.drop_column(table, "response_meta_json")
        op.drop_column(table, "response_body_mode")
