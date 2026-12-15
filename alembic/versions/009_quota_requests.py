"""Quota requests: users ask for more predictions, admins approve or reject."""
from alembic import op
import sqlalchemy as sa

revision = "009_quota_requests"
down_revision = "008_self_training_registry"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "quota_requests" in inspector.get_table_names():
        return
    op.create_table(
        "quota_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requested_amount", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False, server_default="web"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("granted_amount", sa.Integer(), nullable=True),
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("quota_before", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_quota_requests_user_id", "quota_requests", ["user_id"])
    op.create_index("ix_quota_requests_status", "quota_requests", ["status"])
    op.create_index("ix_quota_requests_created_at", "quota_requests", ["created_at"])


def downgrade():
    op.drop_table("quota_requests")
