"""Separate identity role, revocable sessions, and explicit user/workspace context."""
import re
from alembic import op, context
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe role")
    # Password/login are provisioned out of band, never persisted in migrations.
    op.execute("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='messenger_identity') THEN CREATE ROLE messenger_identity NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS; END IF; END $$")
    op.create_table("user_credentials",
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("password_hash", sa.Text, nullable=False), sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("totp_secret_ciphertext", sa.Text), sa.Column("pending_totp_ciphertext", sa.Text),
        sa.Column("pending_totp_expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_totp_counter", sa.BigInteger, nullable=False, server_default="-1"),
        sa.Column("locale", sa.Text, nullable=False, server_default="ru"),
        sa.Column("timezone", sa.Text, nullable=False, server_default="UTC"))
    op.create_table("user_sessions",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("verifier", sa.String(64), nullable=False), sa.Column("csrf_verifier", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mfa_verified", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)))
    op.create_table("identity_tokens",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("user_id", sa.UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.Text, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), sa.Column("used_at", sa.DateTime(timezone=True)))
    op.create_table("identity_rate_limits", sa.Column("bucket", sa.String(64), primary_key=True),
        sa.Column("window", sa.BigInteger, primary_key=True), sa.Column("count", sa.Integer, nullable=False))
    op.create_table("identity_audit", sa.Column("id", sa.UUID, primary_key=True), sa.Column("user_id", sa.UUID),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.execute("GRANT USAGE ON SCHEMA public TO messenger_identity")
    for table in ("users", "user_credentials", "user_sessions", "identity_tokens", "identity_rate_limits"):
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON "{table}" TO messenger_identity')
    op.execute("GRANT INSERT ON identity_audit TO messenger_identity")
    op.add_column("workspaces", sa.Column("created_by_user_id", sa.UUID, sa.ForeignKey("users.id")))
    op.add_column("workspaces", sa.Column("region", sa.Text, nullable=False, server_default="local"))
    op.add_column("memberships", sa.Column("all_accounts", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("memberships", sa.Column("account_ids", sa.ARRAY(sa.UUID), nullable=False, server_default="{}"))
    op.add_column("api_keys", sa.Column("created_by_user_id", sa.UUID, sa.ForeignKey("users.id")))
    op.add_column("api_keys", sa.Column("last_used_at", sa.DateTime(timezone=True)))
    op.add_column("api_keys", sa.Column("label", sa.Text, nullable=False, server_default="API key"))
    op.alter_column("messages", "api_key_id", nullable=True)
    op.add_column("messages", sa.Column("actor_user_id", sa.UUID, sa.ForeignKey("users.id")))
    op.add_column("messages", sa.Column("actor_origin", sa.Text, nullable=False, server_default="integration"))
    op.execute("UPDATE memberships SET all_accounts=true WHERE role IN ('owner','admin')")
    op.execute(f'GRANT INSERT, UPDATE ON workspaces, memberships TO "{role}"')
    user = "NULLIF(current_setting('app.user_id', true), '')::uuid"
    op.execute(f"CREATE POLICY membership_self_read ON memberships FOR SELECT USING (user_id={user} AND revoked_at IS NULL)")
    op.execute(f"CREATE POLICY workspace_self_read ON workspaces FOR SELECT USING (EXISTS (SELECT 1 FROM memberships WHERE memberships.tenant_id=workspaces.id AND memberships.user_id={user} AND memberships.revoked_at IS NULL))")
    op.execute(f"CREATE POLICY workspace_creator ON workspaces FOR INSERT WITH CHECK (created_by_user_id={user})")


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use forward migration/verified restore")
