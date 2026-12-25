"""Trained model files stored in the database, so a deploy does not lose them."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMBLOB

revision = "017_model_file_parts"
down_revision = "016_training_run_status"
branch_labels = None
depends_on = None


def upgrade():
    if "model_file_parts" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "model_file_parts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("data", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=False),
        sa.Column("created_at", sa.DateTime()),
        sa.UniqueConstraint("name", "part", name="uq_model_file_part"),
    )


def downgrade():
    op.drop_table("model_file_parts")
