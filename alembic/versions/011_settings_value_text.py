"""settings.value VARCHAR(512) -> TEXT.

The supported-pairs list is longer than 512 characters; MySQL silently cut it, which
dropped every pair after the cut (XAUUSD among them) and left a fragment like "X".
Also repairs a pair list that was already cut.
"""
import re

from alembic import op
import sqlalchemy as sa

revision = "011_settings_value_text"
down_revision = "010_user_preferences"
branch_labels = None
depends_on = None

_PAIR = re.compile(r"^[A-Z]{6}$")


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":  # SQLite does not enforce VARCHAR length
        op.alter_column("settings", "value", existing_type=sa.String(512), type_=sa.Text(),
                        existing_nullable=False)
    for key in ("supported_pairs", "disabled_pairs"):
        row = bind.execute(sa.text("SELECT value FROM settings WHERE `key` = :k" if bind.dialect.name == "mysql"
                                   else "SELECT value FROM settings WHERE key = :k"), {"k": key}).fetchone()
        if not row or not row[0]:
            continue
        cleaned = ",".join(p for p in (s.strip().upper() for s in row[0].split(",")) if _PAIR.match(p))
        if cleaned != row[0]:
            bind.execute(sa.text("UPDATE settings SET value = :v WHERE `key` = :k" if bind.dialect.name == "mysql"
                                 else "UPDATE settings SET value = :v WHERE key = :k"), {"v": cleaned, "k": key})


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        op.alter_column("settings", "value", existing_type=sa.Text(), type_=sa.String(512),
                        existing_nullable=False)
