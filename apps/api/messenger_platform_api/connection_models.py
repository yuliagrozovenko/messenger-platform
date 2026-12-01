"""Scoped durable MAX fixture connections; global verified bot ownership."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import models as m


attempts = sa.Table("max_bot_connection_attempts", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("actor_session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("token_ciphertext", sa.Text),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("claim_id", UUID(as_uuid=True)), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
    sa.Column("error_code", sa.Text), sa.Column("finished_at", sa.DateTime(timezone=True)), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_max_attempt_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.CheckConstraint("state IN ('pending','verifying','succeeded','failed','cancelled','expired')", name="ck_max_attempt_state"),
    sa.CheckConstraint("generation > 0 AND synthetic", name="ck_max_attempt_provenance"),
    sa.CheckConstraint("(state IN ('pending','verifying') AND token_ciphertext IS NOT NULL AND finished_at IS NULL) OR "
        "(state IN ('succeeded','failed','cancelled','expired') AND token_ciphertext IS NULL AND finished_at IS NOT NULL)",
        name="ck_max_attempt_secret_lifetime"),
    sa.CheckConstraint("(state='verifying' AND claim_id IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
        "(state<>'verifying' AND claim_id IS NULL AND claim_expires_at IS NULL)", name="ck_max_attempt_claim"))
sa.Index("uq_max_active_attempt", attempts.c.tenant_id, attempts.c.account_id, unique=True,
    postgresql_where=sa.text("state IN ('pending','verifying')"))

identity_owners = sa.Table("max_bot_identity_owners", m.metadata,
    sa.Column("provider_bot_id", sa.Text, primary_key=True), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", name="uq_max_owner_account"),
    sa.UniqueConstraint("tenant_id", "account_id", "provider_bot_id", name="uq_max_owner_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.CheckConstraint("CASE WHEN provider_bot_id ~ '^[1-9][0-9]{0,18}$' THEN "
        "provider_bot_id::numeric <= 9223372036854775807 ELSE FALSE END", name="ck_max_owner_identity"))

connections = sa.Table("max_bot_connections", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("attempt_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("provider_bot_id", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("token_ciphertext", sa.Text),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("verification_source", sa.Text, nullable=False), sa.Column("contract_version", sa.Text, nullable=False),
    sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False), m.created(),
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
sa.Index("uq_max_ready_connection", connections.c.tenant_id, connections.c.account_id, unique=True,
    postgresql_where=sa.text("state='ready'"))
