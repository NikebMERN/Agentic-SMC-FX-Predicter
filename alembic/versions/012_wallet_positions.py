"""Paper wallet positions (lot sized from balance, settled at stop/target).

Revision ID: 012_wallet_positions
Revises: 011_settings_value_text
"""
from alembic import op
import sqlalchemy as sa

revision = "012_wallet_positions"
down_revision = "011_settings_value_text"
branch_labels = None
depends_on = None


def upgrade():
    if "wallet_positions" in sa.inspect(op.get_bind()).get_table_names():
        return  # created by the app's startup create_all
    op.create_table(
        "wallet_positions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("account_id", sa.Integer, sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("prediction_id", sa.Integer, sa.ForeignKey("prediction_reviews.id", ondelete="CASCADE"), nullable=False, unique=True, index=True),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("entry_price", sa.Float, nullable=False),
        sa.Column("stop_loss", sa.Float, nullable=False),
        sa.Column("take_profit", sa.Float, nullable=False),
        sa.Column("lot_size", sa.Float, nullable=False),
        sa.Column("risk_amount", sa.Float, nullable=False),
        sa.Column("reward_amount", sa.Float, nullable=False),
        sa.Column("risk_pct", sa.Float, nullable=True),
        sa.Column("balance_at_entry", sa.Float, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="open", index=True),
        sa.Column("close_reason", sa.String(128), nullable=True),
        sa.Column("pnl", sa.Float, nullable=True),
        sa.Column("balance_before", sa.Float, nullable=True),
        sa.Column("balance_after", sa.Float, nullable=True),
        sa.Column("opened_at", sa.DateTime, nullable=False),
        sa.Column("last_checked_at", sa.DateTime, nullable=True),
        sa.Column("closed_at", sa.DateTime, nullable=True),
    )


def downgrade():
    op.drop_table("wallet_positions")
