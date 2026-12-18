"""Entry watches: a user picks a BUY/SELL signal and is messaged when price reaches
its entry zone (one prediction, refunded if the setup ends without becoming enterable).
"""
from alembic import op
import sqlalchemy as sa

revision = "015_entry_watches"
down_revision = "014_email_verification"
branch_labels = None
depends_on = None


def upgrade():
    if "entry_watches" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "entry_watches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("prediction_reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("stop_loss", sa.Float(), nullable=False),
        sa.Column("take_profit", sa.Float(), nullable=False),
        sa.Column("zone_low", sa.Float(), nullable=False),
        sa.Column("zone_high", sa.Float(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="watching"),
        sa.Column("status_reason", sa.String(255)),
        sa.Column("charged", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_price", sa.Float()),
        sa.Column("last_checked_at", sa.DateTime()),
        sa.Column("notified_at", sa.DateTime()),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime()),
        sa.Column("updated_at", sa.DateTime()),
    )
    op.create_index("ix_entry_watches_user_id", "entry_watches", ["user_id"])
    op.create_index("ix_entry_watches_review_id", "entry_watches", ["review_id"])
    op.create_index("ix_entry_watches_status", "entry_watches", ["status"])
    op.create_index("ix_entry_watches_expires_at", "entry_watches", ["expires_at"])
    op.create_index("ix_entry_watches_user_status", "entry_watches", ["user_id", "status"])


def downgrade():
    op.drop_table("entry_watches")
