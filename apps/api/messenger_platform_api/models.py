import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY, TSVECTOR

metadata = sa.MetaData()


def uid():
    return sa.Column("id", UUID(as_uuid=True), primary_key=True)


def tenant():
    return sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

users = sa.Table("users", metadata, uid(), sa.Column("email", sa.Text, nullable=False, unique=True), created())
workspaces = sa.Table("workspaces", metadata, uid(), sa.Column("name", sa.Text, nullable=False),
    sa.Column("created_by_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id")),
    sa.Column("region", sa.Text, nullable=False, server_default="local"), created())
memberships = sa.Table("memberships", metadata, uid(), tenant(),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("role", sa.Text, nullable=False), sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("access_generation", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("all_accounts", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("account_ids", ARRAY(UUID(as_uuid=True)), nullable=False, server_default="{}"),
    sa.UniqueConstraint("tenant_id", "user_id"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_membership_tenant_id"),
    sa.UniqueConstraint("tenant_id", "id", "user_id", name="uq_membership_tenant_actor"),
    sa.CheckConstraint("access_generation > 0", name="ck_membership_access_generation"))
invitations = sa.Table("workspace_invitations", metadata, uid(), tenant(),
    sa.Column("email", sa.Text, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
    sa.Column("role", sa.Text, nullable=False), sa.Column("all_accounts", sa.Boolean, nullable=False),
    sa.Column("account_ids", ARRAY(UUID(as_uuid=True)), nullable=False),
    sa.Column("invited_by_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("used_at", sa.DateTime(timezone=True)), sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("mail_state", sa.Text, nullable=False, server_default="legacy"),
    sa.Column("mail_ciphertext", sa.Text),
    sa.Column("mail_attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("mail_next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("mail_claim_id", UUID(as_uuid=True)),
    sa.Column("mail_claim_expires_at", sa.DateTime(timezone=True)),
    sa.Column("mail_last_error", sa.Text), sa.Column("mail_delivered_at", sa.DateTime(timezone=True)), created(),
    sa.CheckConstraint("mail_state IN ('legacy','pending','dispatching','delivered','dead_letter','canceled','expired')", name="ck_invitation_mail_state"),
    sa.CheckConstraint("mail_attempts >= 0 AND mail_attempts <= 12", name="ck_invitation_mail_attempts"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_invitation_tenant_id"))
sa.Index("ix_invitation_mail_ready", invitations.c.tenant_id, invitations.c.mail_state, invitations.c.mail_next_attempt_at)
accounts = sa.Table("messenger_accounts", metadata, uid(), tenant(),
    sa.Column("name", sa.Text, nullable=False), sa.Column("connector_type", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False), sa.Column("generation", sa.Integer, nullable=False, server_default="1"),
    sa.Column("next_sequence", sa.BigInteger, nullable=False, server_default="0"), created(),
    sa.Column("next_inbox_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.CheckConstraint("next_inbox_sequence >= 0", name="ck_account_inbox_sequence"),
    sa.UniqueConstraint("tenant_id", "id"))
api_keys = sa.Table("api_keys", metadata, uid(), tenant(),
    sa.Column("created_by_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id")),
    sa.Column("last_used_at", sa.DateTime(timezone=True)),
    sa.Column("label", sa.Text, nullable=False, server_default="API key"),
    sa.Column("verifier", sa.String(64), nullable=False), sa.Column("prefix", sa.String(16), nullable=False),
    sa.Column("account_ids", ARRAY(UUID(as_uuid=True)), nullable=False),
    sa.Column("actions", ARRAY(sa.Text), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)), created(), sa.UniqueConstraint("tenant_id", "id"))
quotas = sa.Table("workspace_quotas", metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    sa.Column("current_billing_period_id", UUID(as_uuid=True), nullable=False),
    sa.Column("send_limit", sa.Integer, nullable=False),
    sa.Column("reserved", sa.Integer, nullable=False, server_default="0"),
    sa.Column("committed", sa.Integer, nullable=False, server_default="0"),
    sa.CheckConstraint("reserved >= 0 AND committed >= 0 AND send_limit >= 0"),
    sa.ForeignKeyConstraint(["tenant_id", "current_billing_period_id"],
        ["billing_periods.tenant_id", "billing_periods.id"], name="fk_workspace_quota_billing_period"))
messages = sa.Table("messages", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("conversation_sequence", sa.BigInteger, nullable=False),
    sa.Column("conversation_control_version", sa.BigInteger),
    sa.Column("reply_covers_incoming_sequence", sa.BigInteger),
    sa.Column("reply_confirmed_at", sa.DateTime(timezone=True)),
    sa.Column("provider_timestamp", sa.DateTime(timezone=True)),
    sa.Column("actor_membership_id", UUID(as_uuid=True)),
    sa.Column("api_key_id", UUID(as_uuid=True)),
    sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id")),
    sa.Column("actor_origin", sa.Text, nullable=False, server_default="integration"),
    sa.Column("direction", sa.Text, nullable=False, server_default="outbound"),
    sa.Column("source", sa.Text, nullable=False, server_default="live"),
    sa.Column("operation_id", UUID(as_uuid=True), unique=True),
    sa.Column("idempotency_key", sa.String(128)),
    sa.Column("request_hash", sa.String(64)),
    sa.Column("request_hash_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("idempotency_expires_at", sa.DateTime(timezone=True)),
    sa.Column("chat_id", sa.Text),
    sa.Column("destination_kind", sa.Text, nullable=False, server_default="chat"),
    sa.Column("destination_id", sa.Text, nullable=False),
    sa.Column("observed_provider_chat_id", sa.Text),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("search_vector", TSVECTOR, sa.Computed("to_tsvector('simple'::regconfig, coalesce(text,''))", persisted=True)),
    sa.Column("client_reference", sa.Text), sa.Column("status", sa.Text, nullable=False),
    sa.Column("provider_message_id", sa.Text), sa.Column("error_code", sa.Text),
    sa.Column("not_before", sa.DateTime(timezone=True)),
    sa.Column("expires_at", sa.DateTime(timezone=True)), created(),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.UniqueConstraint("tenant_id", "account_id", "idempotency_key"),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "conversation_sequence",
        name="uq_message_conversation_sequence"),
    sa.CheckConstraint("direction IN ('inbound','outbound')", name="ck_message_direction"),
    sa.CheckConstraint("source IN ('live','history_import')", name="ck_message_source"),
    sa.CheckConstraint("reply_covers_incoming_sequence IS NULL OR (direction='outbound' AND source='live' "
        "AND reply_covers_incoming_sequence >= 0 AND reply_covers_incoming_sequence < conversation_sequence)",
        name="ck_message_reply_coverage"),
    sa.CheckConstraint("reply_confirmed_at IS NULL OR (direction='outbound' AND source='live' "
        "AND reply_covers_incoming_sequence IS NOT NULL AND isfinite(reply_confirmed_at))",
        name="ck_message_reply_confirmation"),
    sa.CheckConstraint("request_hash_version IN (1,2)", name="ck_message_request_hash_version"),
    sa.CheckConstraint("conversation_sequence > 0 AND (conversation_control_version IS NULL OR "
        "conversation_control_version > 0)", name="ck_message_conversation_sequence"),
    sa.CheckConstraint("actor_membership_id IS NULL OR (actor_origin='operator' AND actor_user_id IS NOT NULL)",
        name="ck_message_actor_membership"),
    sa.CheckConstraint("destination_kind IN ('chat','user') AND length(destination_id) BETWEEN 1 AND 512 AND "
        "((destination_kind='chat' AND chat_id IS NOT NULL AND chat_id=destination_id) OR "
        "(destination_kind='user' AND chat_id IS NULL))", name="ck_message_destination"),
    sa.CheckConstraint("direction='inbound' OR (operation_id IS NOT NULL AND idempotency_key IS NOT NULL AND request_hash IS NOT NULL AND idempotency_expires_at IS NOT NULL AND not_before IS NOT NULL AND expires_at IS NOT NULL)", name="ck_outbound_command_fields"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "destination_kind", "destination_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id",
         "conversations.destination_kind", "conversations.destination_id"], name="fk_message_conversation_identity"),
    sa.ForeignKeyConstraint(["tenant_id", "actor_membership_id", "actor_user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name="fk_message_actor_membership"),
    sa.ForeignKeyConstraint(["tenant_id", "api_key_id"], ["api_keys.tenant_id", "api_keys.id"]))
sa.Index("uq_inbound_provider_message", messages.c.tenant_id, messages.c.account_id,
    messages.c.destination_kind, messages.c.destination_id,
    messages.c.provider_message_id, unique=True,
    postgresql_where=sa.text("direction='inbound' AND provider_message_id IS NOT NULL"))
sa.Index("ix_message_search_vector", messages.c.search_vector, postgresql_using="gin")
outbox = sa.Table("outbox_jobs", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("generation", sa.Integer),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True)), created(),
    sa.Column("claim_id", UUID(as_uuid=True)), sa.Column("connection_id", UUID(as_uuid=True)),
    sa.Column("owner_lease_token", UUID(as_uuid=True)), sa.Column("dispatch_phase", sa.Text),
    sa.Column("dispatch_started_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("tenant_id", "message_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.CheckConstraint("dispatch_phase IS NULL OR dispatch_phase IN ('prepared','started')", name="ck_outbox_jobs_dispatch_phase"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
        ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"],
        name="fk_outbox_jobs_max_connection"))
usage = sa.Table("usage_ledger", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("billing_period_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), created(),
    sa.UniqueConstraint("tenant_id", "message_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.CheckConstraint("state IN ('reserved', 'committed', 'released')"),
    sa.ForeignKeyConstraint(["tenant_id", "billing_period_id"],
        ["billing_periods.tenant_id", "billing_periods.id"], name="fk_usage_billing_period"))
attempts = sa.Table("message_attempts", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("status", sa.Text, nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)), created(),
    sa.Column("claim_id", UUID(as_uuid=True)), sa.Column("connection_id", UUID(as_uuid=True)),
    sa.Column("owner_lease_token", UUID(as_uuid=True)), sa.Column("dispatch_phase", sa.Text),
    sa.Column("dispatch_started_at", sa.DateTime(timezone=True)), sa.Column("result_evidence", JSONB),
    sa.UniqueConstraint("tenant_id", "claim_id", name="uq_message_attempt_claim"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.CheckConstraint("dispatch_phase IS NULL OR dispatch_phase IN ('prepared','started')", name="ck_message_attempts_dispatch_phase"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
        ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"],
        name="fk_message_attempts_max_connection"))
events = sa.Table("event_log", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("sequence", sa.BigInteger, nullable=False), sa.Column("event_type", sa.Text, nullable=False),
    sa.Column("body", JSONB, nullable=False), created(),
    sa.UniqueConstraint("tenant_id", "account_id", "sequence"),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]))
webhook_endpoints = sa.Table("webhook_endpoints", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("url", sa.Text, nullable=False), sa.Column("secret_ciphertext", sa.Text, nullable=False),
    sa.Column("secret_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("previous_secret_ciphertext", sa.Text), sa.Column("previous_secret_version", sa.Integer),
    sa.Column("previous_secret_expires_at", sa.DateTime(timezone=True)), sa.Column("rotated_at", sa.DateTime(timezone=True)),
    sa.Column("transport_mode", sa.Text, nullable=False, server_default="public_https"),
    sa.Column("verification_state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("verification_generation", sa.Integer, nullable=False, server_default="1"),
    sa.Column("verified_at", sa.DateTime(timezone=True)),
    sa.Column("schema_version", sa.Text, nullable=False, server_default="v1"),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()), created(),
    sa.CheckConstraint("(transport_mode='public_https' AND verification_state IN ('pending','verified')) OR "
        "(transport_mode='development_loopback' AND verification_state='development_exempt')", name="ck_webhook_verification_mode"),
    sa.CheckConstraint("verification_generation > 0 AND schema_version='v1'", name="ck_webhook_endpoint_version"),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]))
webhook_verifications = sa.Table("webhook_verifications", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("endpoint_id", UUID(as_uuid=True), nullable=False),
    sa.Column("idempotency_key", sa.String(128), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("secret_version", sa.Integer, nullable=False),
    sa.Column("challenge_ciphertext", sa.Text), sa.Column("state", sa.Text, nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempt_token", UUID(as_uuid=True)), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
    sa.Column("last_http_status", sa.Integer), sa.Column("last_error", sa.Text),
    sa.Column("finished_at", sa.DateTime(timezone=True)), created(),
    sa.CheckConstraint("state IN ('pending','verifying','succeeded','failed','expired','cancelled')", name="ck_webhook_verification_state"),
    sa.UniqueConstraint("tenant_id", "endpoint_id", "idempotency_key", name="uq_webhook_verification_request"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "endpoint_id"], ["webhook_endpoints.tenant_id", "webhook_endpoints.account_id", "webhook_endpoints.id"]))
sa.Index("uq_webhook_verification_active", webhook_verifications.c.endpoint_id, unique=True,
    postgresql_where=webhook_verifications.c.state.in_(["pending", "verifying"]))
sa.Index("ix_webhook_verification_due", webhook_verifications.c.tenant_id, webhook_verifications.c.state, webhook_verifications.c.created_at)
deliveries = sa.Table("webhook_deliveries", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("endpoint_id", UUID(as_uuid=True), nullable=False), sa.Column("event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True)), sa.Column("last_http_status", sa.Integer),
    sa.Column("attempt_token", UUID(as_uuid=True)),
    sa.Column("cycle_started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("replay_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_error", sa.Text), created(), sa.UniqueConstraint("endpoint_id", "event_id"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_webhook_delivery_scope"),
    sa.CheckConstraint("replay_count BETWEEN 0 AND 10", name="ck_webhook_replay_count"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "endpoint_id"], ["webhook_endpoints.tenant_id", "webhook_endpoints.account_id", "webhook_endpoints.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "event_id"], ["event_log.tenant_id", "event_log.account_id", "event_log.id"]))
webhook_replay_requests = sa.Table("webhook_replay_requests", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("delivery_id", UUID(as_uuid=True), nullable=False),
    sa.Column("idempotency_key", sa.String(128), nullable=False), sa.Column("replay_number", sa.Integer, nullable=False),
    created(), sa.UniqueConstraint("tenant_id", "delivery_id", "idempotency_key", name="uq_webhook_replay_request"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "delivery_id"], ["webhook_deliveries.tenant_id", "webhook_deliveries.account_id", "webhook_deliveries.id"]))
audit = sa.Table("audit_log", metadata, uid(), tenant(),
    sa.Column("actor_user_id", UUID(as_uuid=True)),
    sa.Column("actor_key_id", UUID(as_uuid=True)), sa.Column("action", sa.Text, nullable=False),
    sa.Column("object_id", UUID(as_uuid=True)), created())

sa.Index("ix_outbox_state_created", outbox.c.tenant_id, outbox.c.state, outbox.c.created_at)
sa.Index("ix_deliveries_due", deliveries.c.tenant_id, deliveries.c.state, deliveries.c.next_attempt_at)
worker_assignments=sa.Table("worker_assignments",metadata,
    sa.Column("tenant_id",UUID(as_uuid=True),sa.ForeignKey("workspaces.id"),primary_key=True),
    sa.Column("worker_group",sa.Text,nullable=False),
    sa.Column("enabled",sa.Boolean,nullable=False,server_default=sa.true()))
# Extensions register connection tables after this module finishes importing.
# Do not resolve cross-module foreign keys before that registration occurs.
TENANT_TABLES = [t for t in metadata.tables.values() if t is not users]
