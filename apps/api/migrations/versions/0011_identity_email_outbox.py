"""Encrypted durable identity email; only the dedicated identity role may dispatch."""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint("uq_identity_token_user", "identity_tokens", ["user_id", "id"])
    op.create_unique_constraint("uq_identity_notification_user", "identity_notifications", ["user_id", "id"])
    op.create_table("identity_email_outbox",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.Text, nullable=False), sa.Column("payload_ciphertext", sa.Text),
        sa.Column("token_id", sa.UUID), sa.Column("notification_id", sa.UUID),
        sa.Column("state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("attempt_token", sa.UUID), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)), sa.Column("last_error", sa.Text),
        sa.UniqueConstraint("token_id", name="uq_identity_email_token"),
        sa.UniqueConstraint("notification_id", name="uq_identity_email_notification"),
        sa.ForeignKeyConstraint(["user_id", "token_id"], ["identity_tokens.user_id", "identity_tokens.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id", "notification_id"], ["identity_notifications.user_id", "identity_notifications.id"], ondelete="CASCADE"),
        sa.CheckConstraint("state IN ('pending','delivering','delivered','expired','dead_letter')", name="ck_identity_email_state"),
        sa.CheckConstraint("attempts >= 0", name="ck_identity_email_attempts"),
        sa.CheckConstraint("(purpose IN ('verify_email','reset_password') AND token_id IS NOT NULL AND notification_id IS NULL) OR "
            "(purpose='security_notification' AND token_id IS NULL AND notification_id IS NOT NULL)", name="ck_identity_email_purpose"))
    op.create_index("ix_identity_email_due", "identity_email_outbox", ["state", "next_attempt_at"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON identity_email_outbox TO messenger_identity")


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use forward migration/verified restore")
