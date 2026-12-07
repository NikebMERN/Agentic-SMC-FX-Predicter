"""Self-training registry columns: shadow reviews + outcome R/hold + status vocab."""
from alembic import op
import sqlalchemy as sa

revision = "008_self_training_registry"
down_revision = "007_model_display_names"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    pr_cols = {c["name"] for c in inspector.get_columns("prediction_reviews")}
    if "is_shadow" not in pr_cols:
        op.add_column(
            "prediction_reviews",
            sa.Column("is_shadow", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
        op.create_index("ix_prediction_reviews_is_shadow", "prediction_reviews", ["is_shadow"])
    if "shadow_reason" not in pr_cols:
        op.add_column(
            "prediction_reviews",
            sa.Column("shadow_reason", sa.String(64), nullable=True),
        )

    so_cols = {c["name"] for c in inspector.get_columns("signal_outcomes")}
    if "r_multiple" not in so_cols:
        op.add_column("signal_outcomes", sa.Column("r_multiple", sa.Float(), nullable=True))
    if "hold_hours" not in so_cols:
        op.add_column("signal_outcomes", sa.Column("hold_hours", sa.Float(), nullable=True))

    # Normalize legacy model status vocabulary
    op.execute("UPDATE model_versions SET status='champion' WHERE is_active=1 AND status IN ('ACTIVE','CANDIDATE')")
    op.execute("UPDATE model_versions SET status='champion' WHERE status='ACTIVE'")
    op.execute("UPDATE model_versions SET status='challenger' WHERE is_active=0 AND status='CANDIDATE'")
    op.execute("UPDATE model_versions SET status='retired' WHERE status IN ('ARCHIVED','DISCARDED')")


def downgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    pr_cols = {c["name"] for c in inspector.get_columns("prediction_reviews")}
    if "shadow_reason" in pr_cols:
        op.drop_column("prediction_reviews", "shadow_reason")
    if "is_shadow" in pr_cols:
        op.drop_index("ix_prediction_reviews_is_shadow", table_name="prediction_reviews")
        op.drop_column("prediction_reviews", "is_shadow")
    so_cols = {c["name"] for c in inspector.get_columns("signal_outcomes")}
    if "hold_hours" in so_cols:
        op.drop_column("signal_outcomes", "hold_hours")
    if "r_multiple" in so_cols:
        op.drop_column("signal_outcomes", "r_multiple")
