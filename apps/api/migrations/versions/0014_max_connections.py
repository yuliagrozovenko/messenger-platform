"""MAX fixture-only identity attempts, immutable verified ownership and versions."""
import re
from alembic import context, op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    op.create_table("max_bot_connection_attempts",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("actor_user_id", sa.UUID, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_session_id", sa.UUID, nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("token_ciphertext", sa.Text), sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_id", sa.UUID), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.Text), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_max_attempt_scope"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
        sa.CheckConstraint("state IN ('pending','verifying','succeeded','failed','cancelled','expired')", name="ck_max_attempt_state"),
        sa.CheckConstraint("generation > 0 AND synthetic", name="ck_max_attempt_provenance"),
        sa.CheckConstraint("(state IN ('pending','verifying') AND token_ciphertext IS NOT NULL AND finished_at IS NULL) OR "
            "(state IN ('succeeded','failed','cancelled','expired') AND token_ciphertext IS NULL AND finished_at IS NOT NULL)",
            name="ck_max_attempt_secret_lifetime"),
        sa.CheckConstraint("(state='verifying' AND claim_id IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
            "(state<>'verifying' AND claim_id IS NULL AND claim_expires_at IS NULL)", name="ck_max_attempt_claim"))
    op.create_index("uq_max_active_attempt", "max_bot_connection_attempts", ["tenant_id", "account_id"],
        unique=True, postgresql_where=sa.text("state IN ('pending','verifying')"))
    op.create_table("max_bot_identity_owners",
        sa.Column("provider_bot_id", sa.Text, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", name="uq_max_owner_account"),
        sa.UniqueConstraint("tenant_id", "account_id", "provider_bot_id", name="uq_max_owner_scope"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
        sa.CheckConstraint("CASE WHEN provider_bot_id ~ '^[1-9][0-9]{0,18}$' THEN "
            "provider_bot_id::numeric <= 9223372036854775807 ELSE FALSE END", name="ck_max_owner_identity"))
    op.create_table("max_bot_connections",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("attempt_id", sa.UUID, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False), sa.Column("provider_bot_id", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False), sa.Column("token_ciphertext", sa.Text),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("verification_source", sa.Text, nullable=False), sa.Column("contract_version", sa.Text, nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_max_connection_scope"),
        sa.UniqueConstraint("tenant_id", "account_id", "generation", name="uq_max_connection_generation"),
        sa.UniqueConstraint("tenant_id", "account_id", "attempt_id", name="uq_max_connection_attempt"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "attempt_id"],
            ["max_bot_connection_attempts.tenant_id", "max_bot_connection_attempts.account_id", "max_bot_connection_attempts.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "provider_bot_id"],
            ["max_bot_identity_owners.tenant_id", "max_bot_identity_owners.account_id", "max_bot_identity_owners.provider_bot_id"]),
        sa.CheckConstraint("state IN ('ready','superseded','disconnected')", name="ck_max_connection_state"),
        sa.CheckConstraint("generation > 0 AND synthetic AND verification_source='mock_max_get_me' "
            "AND contract_version='max-bot-v1'", name="ck_max_connection_provenance"),
        sa.CheckConstraint("(state='ready' AND token_ciphertext IS NOT NULL) OR "
            "(state<>'ready' AND token_ciphertext IS NULL)", name="ck_max_connection_secret_lifetime"))
    op.create_index("uq_max_ready_connection", "max_bot_connections", ["tenant_id", "account_id"],
        unique=True, postgresql_where=sa.text("state='ready'"))
    for name in ("max_bot_connection_attempts", "max_bot_identity_owners", "max_bot_connections"):
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'''CREATE POLICY tenant_isolation ON "{name}" USING
            (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)''')
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{name}" TO "{role}"')


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use verified restore/forward migration")
