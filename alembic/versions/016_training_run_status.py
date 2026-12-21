"""training_runs.status: room for COMPLETED_WITH_ERRORS (21 characters).

With 16 characters MySQL/TiDB rejected that status, so a run that trained some models and
failed on others was reported as failed.
"""
from alembic import op
import sqlalchemy as sa

revision = "016_training_run_status"
down_revision = "015_entry_watches"
branch_labels = None
depends_on = None


def _resize(old: int, new: int) -> None:
    with op.batch_alter_table("training_runs") as batch:
        batch.alter_column("status", existing_type=sa.String(old), type_=sa.String(new), existing_nullable=False)


def upgrade():
    _resize(16, 32)


def downgrade():
    op.execute("UPDATE training_runs SET status = 'COMPLETED' WHERE status = 'COMPLETED_WITH_ERRORS'")
    _resize(32, 16)
