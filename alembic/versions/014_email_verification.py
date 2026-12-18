"""Email verification and one free trial per person.

users: email_verified_at, email_canonical (gmail dots/+tags removed, lowercase),
signup_ip_hash / signup_device_hash (salted SHA-256, never the raw values) and
trial_granted_at. New table email_verifications holds hashed one-time codes.

Existing accounts are treated as verified and as having used their trial, so nobody
already signed up is locked out, and their canonical emails are filled in.
"""
from alembic import op
import sqlalchemy as sa

revision = "014_email_verification"
down_revision = "013_training_admin_lock"
branch_labels = None
depends_on = None

NEW_COLUMNS = (
    ("email_verified_at", sa.DateTime()),
    ("email_canonical", sa.String(120)),
    ("signup_ip_hash", sa.String(64)),
    ("signup_device_hash", sa.String(64)),
    ("trial_granted_at", sa.DateTime()),
)


def _canonical(email: str) -> str:
    local, _, domain = (email or "").strip().lower().partition("@")
    if domain == "googlemail.com":
        domain = "gmail.com"
    local = local.split("+", 1)[0]
    if domain == "gmail.com":
        local = local.replace(".", "")
    return f"{local}@{domain}"[:120]


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("users")}
    for name, type_ in NEW_COLUMNS:
        if name not in columns:  # create_all may have added them already
            op.add_column("users", sa.Column(name, type_, nullable=True))
    indexes = {i["name"] for i in inspector.get_indexes("users")}
    for name in ("email_canonical", "signup_ip_hash", "signup_device_hash", "trial_granted_at"):
        if f"ix_users_{name}" not in indexes:
            op.create_index(f"ix_users_{name}", "users", [name])
    if "email_verifications" not in inspector.get_table_names():
        op.create_table(
            "email_verifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("code_hash", sa.String(255), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("used", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    bind.execute(sa.text(
        "UPDATE users SET email_verified_at = created_at, trial_granted_at = created_at "
        "WHERE email_verified_at IS NULL"
    ))
    bind.execute(sa.text(
        "UPDATE users SET email_verified_at = CURRENT_TIMESTAMP, trial_granted_at = CURRENT_TIMESTAMP "
        "WHERE email_verified_at IS NULL"
    ))
    for user_id, email in bind.execute(sa.text("SELECT id, email FROM users WHERE email_canonical IS NULL")).fetchall():
        bind.execute(sa.text("UPDATE users SET email_canonical = :c WHERE id = :i"), {"c": _canonical(email), "i": user_id})


def downgrade():
    op.drop_table("email_verifications")
    for name in ("email_canonical", "signup_ip_hash", "signup_device_hash", "trial_granted_at"):
        op.drop_index(f"ix_users_{name}", table_name="users")
    for name, _ in NEW_COLUMNS:
        op.drop_column("users", name)
