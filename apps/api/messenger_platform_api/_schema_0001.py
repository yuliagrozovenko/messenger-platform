import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY

metadata = sa.MetaData()


def uid():
    return sa.Column("id", UUID(as_uuid=True), primary_key=True)


def tenant():
    return sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

users = sa.Table("users", metadata, uid(), sa.Column("email", sa.Text, nullable=False, unique=True), created())
workspaces = sa.Table("workspaces", metadata, uid(), sa.Column("name", sa.Text, nullable=False), created())
memberships = sa.Table("memberships", metadata, uid(), tenant(),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("role", sa.Text, nullable=False), sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("tenant_id", "user_id"))
accounts = sa.Table("messenger_accounts", metadata, uid(), tenant(),
    sa.Column("name", sa.Text, nullable=False), sa.Column("connector_type", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False), sa.Column("generation", sa.Integer, nullable=False, server_default="1"),
    sa.Column("next_sequence", sa.BigInteger, nullable=False, server_default="0"), created(),
    sa.UniqueConstraint("tenant_id", "id"))
api_keys = sa.Table("api_keys", metadata, uid(), tenant(),
    sa.Column("verifier", sa.String(64), nullable=False), sa.Column("prefix", sa.String(16), nullable=False),
    sa.Column("account_ids", ARRAY(UUID(as_uuid=True)), nullable=False),
    sa.Column("actions", ARRAY(sa.Text), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)), created(), sa.UniqueConstraint("tenant_id", "id"))
quotas = sa.Table("workspace_quotas", metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    sa.Column("send_limit", sa.Integer, nullable=False),
    sa.Column("reserved", sa.Integer, nullable=False, server_default="0"),
    sa.Column("committed", sa.Integer, nullable=False, server_default="0"),
    sa.CheckConstraint("reserved >= 0 AND committed >= 0 AND send_limit >= 0"))
messages = sa.Table("messages", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("api_key_id", UUID(as_uuid=True), nullable=False),
    sa.Column("operation_id", UUID(as_uuid=True), nullable=False, unique=True),
    sa.Column("idempotency_key", sa.String(128), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("idempotency_expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("chat_id", sa.Text, nullable=False), sa.Column("text", sa.Text, nullable=False),
    sa.Column("client_reference", sa.Text), sa.Column("status", sa.Text, nullable=False),
    sa.Column("provider_message_id", sa.Text), sa.Column("error_code", sa.Text),
    sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), created(),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.UniqueConstraint("tenant_id", "account_id", "idempotency_key"),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "api_key_id"], ["api_keys.tenant_id", "api_keys.id"]))
outbox = sa.Table("outbox_jobs", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("generation", sa.Integer),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True)), created(),
    sa.UniqueConstraint("tenant_id", "message_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]))
usage = sa.Table("usage_ledger", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), created(),
    sa.UniqueConstraint("tenant_id", "message_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.CheckConstraint("state IN ('reserved', 'committed', 'released')"))
attempts = sa.Table("message_attempts", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("status", sa.Text, nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)), created(),
    sa.UniqueConstraint("tenant_id", "message_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]))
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
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()), created(),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]))
deliveries = sa.Table("webhook_deliveries", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("endpoint_id", UUID(as_uuid=True), nullable=False), sa.Column("event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True)), sa.Column("last_http_status", sa.Integer),
    sa.Column("last_error", sa.Text), created(), sa.UniqueConstraint("endpoint_id", "event_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "endpoint_id"], ["webhook_endpoints.tenant_id", "webhook_endpoints.account_id", "webhook_endpoints.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "event_id"], ["event_log.tenant_id", "event_log.account_id", "event_log.id"]))
audit = sa.Table("audit_log", metadata, uid(), tenant(),
    sa.Column("actor_key_id", UUID(as_uuid=True)), sa.Column("action", sa.Text, nullable=False),
    sa.Column("object_id", UUID(as_uuid=True)), created())

sa.Index("ix_outbox_state_created", outbox.c.tenant_id, outbox.c.state, outbox.c.created_at)
sa.Index("ix_deliveries_due", deliveries.c.tenant_id, deliveries.c.state, deliveries.c.next_attempt_at)
TENANT_TABLES = [t for t in metadata.sorted_tables if t is not users]
