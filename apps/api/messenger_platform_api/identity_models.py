"""Global identity storage, available only to a dedicated non-owner identity DB role.

This metadata is separate from tenant data. The identity role cannot read messages.
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

metadata = sa.MetaData()
users_ref = sa.Table("users", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
credentials = sa.Table("user_credentials", metadata,
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("password_hash", sa.Text, nullable=False),
    sa.Column("verified_at", sa.DateTime(timezone=True)),
    sa.Column("totp_secret_ciphertext", sa.Text), sa.Column("pending_totp_ciphertext", sa.Text),
    sa.Column("pending_totp_expires_at", sa.DateTime(timezone=True)),
    sa.Column("last_totp_counter", sa.BigInteger, nullable=False, server_default="-1"),
    sa.Column("mfa_generation", sa.Integer, nullable=False, server_default="0"),
    sa.Column("recovery_generation", sa.Integer, nullable=False, server_default="0"),
    sa.Column("locale", sa.Text, nullable=False, server_default="ru"),
    sa.Column("timezone", sa.Text, nullable=False, server_default="UTC"))
sessions = sa.Table("user_sessions", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("verifier", sa.String(64), nullable=False), sa.Column("csrf_verifier", sa.String(64), nullable=False),
    sa.Column("csrf_ciphertext", sa.Text),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("mfa_verified", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("authentication_method", sa.Text, nullable=False, server_default="password"),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("user_id", "id", name="uq_identity_session_user"),
    sa.CheckConstraint("authentication_method IN ('password','totp','recovery_code')", name="ck_identity_session_method"))
recovery_codes = sa.Table("mfa_recovery_codes", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("used_at", sa.DateTime(timezone=True)), sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("user_id", "verifier", name="uq_mfa_recovery_verifier"))
replacements = sa.Table("mfa_replacements", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("mfa_generation", sa.Integer, nullable=False),
    sa.Column("secret_ciphertext", sa.Text), sa.Column("state", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(["user_id", "session_id"], ["user_sessions.user_id", "user_sessions.id"], ondelete="CASCADE"),
    sa.CheckConstraint("state IN ('pending','confirmed','cancelled','expired')", name="ck_mfa_replacement_state"))
sa.Index("uq_mfa_replacement_pending", replacements.c.user_id, unique=True,
    postgresql_where=sa.text("state='pending'"))
notifications = sa.Table("identity_notifications", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("event", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("local_delivered_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("user_id", "id", name="uq_identity_notification_user"))
tokens = sa.Table("identity_tokens", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("purpose", sa.Text, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), sa.Column("used_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("user_id", "id", name="uq_identity_token_user"))
email_outbox = sa.Table("identity_email_outbox", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("purpose", sa.Text, nullable=False), sa.Column("payload_ciphertext", sa.Text),
    sa.Column("token_id", UUID(as_uuid=True)), sa.Column("notification_id", UUID(as_uuid=True)),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("attempt_token", UUID(as_uuid=True)), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
    sa.Column("finished_at", sa.DateTime(timezone=True)), sa.Column("last_error", sa.Text),
    sa.UniqueConstraint("token_id", name="uq_identity_email_token"),
    sa.UniqueConstraint("notification_id", name="uq_identity_email_notification"),
    sa.ForeignKeyConstraint(["user_id", "token_id"], ["identity_tokens.user_id", "identity_tokens.id"], ondelete="CASCADE"),
    sa.ForeignKeyConstraint(["user_id", "notification_id"], ["identity_notifications.user_id", "identity_notifications.id"], ondelete="CASCADE"),
    sa.CheckConstraint("state IN ('pending','delivering','delivered','expired','dead_letter')", name="ck_identity_email_state"),
    sa.CheckConstraint("attempts >= 0", name="ck_identity_email_attempts"),
    sa.CheckConstraint("(purpose IN ('verify_email','reset_password') AND token_id IS NOT NULL AND notification_id IS NULL) OR "
        "(purpose='security_notification' AND token_id IS NULL AND notification_id IS NOT NULL)", name="ck_identity_email_purpose"))
sa.Index("ix_identity_email_due", email_outbox.c.state, email_outbox.c.next_attempt_at)
rates = sa.Table("identity_rate_limits", metadata,
    sa.Column("bucket", sa.String(64), primary_key=True), sa.Column("window", sa.BigInteger, primary_key=True),
    sa.Column("count", sa.Integer, nullable=False))
audit = sa.Table("identity_audit", metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True), sa.Column("user_id", UUID(as_uuid=True)),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
IDENTITY_TABLES = [t for t in metadata.sorted_tables if t is not users_ref]
