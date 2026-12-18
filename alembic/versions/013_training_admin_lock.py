"""training_records.admin_locked + repair review statuses.

admin_locked: an admin's approve/reject/governance decision is kept by the automatic
re-checks (before, the next page load reset dataset_tier and suspicious).

Repair: reviews were marked "retrain_done" even when the retrain was skipped (no
completed training run exists), which hid them from the default "evaluated" filter.
Those go back to "evaluated".

alert_events.signal_key: "SYMBOL|ACTION|INTERVAL" of the signal an alert was about, so the
scanner can skip the same signal for a few hours (before, nothing identified it and the
duplicate check never matched).

wallet_positions.levels_source: whether the user entered with our lot/stop/target ("ai")
or their own ("own").
"""
from alembic import op
import sqlalchemy as sa

revision = "013_training_admin_lock"
down_revision = "012_wallet_positions"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("training_records")}
    if "admin_locked" not in columns:  # create_all may have added it already
        op.add_column(
            "training_records",
            sa.Column("admin_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    alert_columns = {c["name"] for c in sa.inspect(bind).get_columns("alert_events")}
    if "signal_key" not in alert_columns:
        op.add_column("alert_events", sa.Column("signal_key", sa.String(64), nullable=True))
        op.create_index("ix_alert_events_signal_key", "alert_events", ["signal_key"])
    wallet_columns = {c["name"] for c in sa.inspect(bind).get_columns("wallet_positions")}
    if "levels_source" not in wallet_columns:
        op.add_column("wallet_positions", sa.Column("levels_source", sa.String(8), nullable=True))
    completed = bind.execute(sa.text(
        "SELECT COUNT(*) FROM training_runs WHERE status IN ('COMPLETED', 'COMPLETED_WITH_ERRORS') "
        "AND models_created > 0"
    )).scalar()
    if not completed:
        bind.execute(sa.text(
            "UPDATE prediction_reviews SET status = 'evaluated' WHERE status = 'retrain_done'"
        ))


def downgrade():
    op.drop_column("wallet_positions", "levels_source")
    op.drop_index("ix_alert_events_signal_key", table_name="alert_events")
    op.drop_column("alert_events", "signal_key")
    op.drop_column("training_records", "admin_locked")
