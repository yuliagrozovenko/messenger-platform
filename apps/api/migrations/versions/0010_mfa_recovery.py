"""One-use recovery codes and session-bound authenticator replacement."""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_credentials", sa.Column("mfa_generation", sa.Integer, nullable=False, server_default="0"))
    op.add_column("user_credentials", sa.Column("recovery_generation", sa.Integer, nullable=False, server_default="0"))
    op.execute("UPDATE user_credentials SET mfa_generation=1 WHERE totp_secret_ciphertext IS NOT NULL")
    op.add_column("user_sessions", sa.Column("authentication_method", sa.Text, nullable=False, server_default="password"))
    op.execute("UPDATE user_sessions SET authentication_method='totp' WHERE mfa_verified")
    op.create_unique_constraint("uq_identity_session_user", "user_sessions", ["user_id", "id"])
    op.create_check_constraint("ck_identity_session_method", "user_sessions",
        "authentication_method IN ('password','totp','recovery_code')")
    op.create_table("mfa_recovery_codes",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("generation", sa.Integer, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("used_at", sa.DateTime(timezone=True)), sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "verifier", name="uq_mfa_recovery_verifier"))
    op.create_table("mfa_replacements",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.UUID, nullable=False), sa.Column("mfa_generation", sa.Integer, nullable=False),
        sa.Column("secret_ciphertext", sa.Text), sa.Column("state", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["user_id", "session_id"], ["user_sessions.user_id", "user_sessions.id"], ondelete="CASCADE"),
        sa.CheckConstraint("state IN ('pending','confirmed','cancelled','expired')", name="ck_mfa_replacement_state"))
    op.create_index("uq_mfa_replacement_pending", "mfa_replacements", ["user_id"], unique=True,
        postgresql_where=sa.text("state='pending'"))
    op.create_table("identity_notifications",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("local_delivered_at", sa.DateTime(timezone=True)))
    for table in ("mfa_recovery_codes", "mfa_replacements", "identity_notifications"):
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON "{table}" TO messenger_identity')


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use forward migration/verified restore")
