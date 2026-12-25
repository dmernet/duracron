"""Journal same-volume package ownership changes."""
from alembic import op
from sqlalchemy import text
from app.storage.models import package_moves

revision = "0008_package_moves"
down_revision = "0007_accounting"


def upgrade():
    package_moves.create(op.get_bind(), checkfirst=True)


def downgrade():
    if op.get_bind().scalar(text("SELECT 1 FROM package_moves LIMIT 1")):
        raise RuntimeError("Reconcile package moves first")
    package_moves.drop(op.get_bind(), checkfirst=True)
