"""User preferences shared by web and Telegram (strategy, style, confidence, limits)."""
from alembic import op
import sqlalchemy as sa

revision = "010_user_preferences"
down_revision = "009_quota_requests"
branch_labels = None
depends_on = None


def upgrade():
    if "user_preferences" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "user_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_table("user_preferences")
