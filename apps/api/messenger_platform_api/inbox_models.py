"""Durable, account-scoped receipts and their independently retained evidence."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB
from .models import metadata, uid, tenant, created

connector_credentials = sa.Table("connector_credentials", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("connector_type", sa.Text, nullable=False),
    sa.Column("verifier", sa.String(64), nullable=False), sa.Column("grant_proof", UUID(as_uuid=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)), created(),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.CheckConstraint("generation >= 1"))
provider_inbox = sa.Table("provider_inbox_events", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False), sa.Column("connector_type", sa.Text, nullable=False),
    sa.Column("credential_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_event_id", sa.Text, nullable=False), sa.Column("event_kind", sa.Text, nullable=False),
    sa.Column("payload_hash", sa.String(64), nullable=False), sa.Column("payload", JSONB, nullable=False),
    sa.Column("state", sa.Text, nullable=False), sa.Column("error_code", sa.Text),
    sa.Column("message_id", UUID(as_uuid=True)), sa.Column("processed_at", sa.DateTime(timezone=True)), created(),
    sa.UniqueConstraint("tenant_id", "account_id", "generation", "connector_type", "event_kind", "provider_event_id", name="uq_provider_receipt_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "credential_id"], ["connector_credentials.tenant_id", "connector_credentials.account_id", "connector_credentials.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]))
delivery_evidence = sa.Table("delivery_evidence", metadata, uid(), tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("message_id", UUID(as_uuid=True), nullable=False),
    sa.Column("receipt_id", UUID(as_uuid=True), nullable=False), sa.Column("status", sa.Text, nullable=False),
    sa.Column("proof", JSONB, nullable=False), sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("applied", sa.Boolean, nullable=False), created(),
    sa.UniqueConstraint("receipt_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "receipt_id"], ["provider_inbox_events.tenant_id", "provider_inbox_events.account_id", "provider_inbox_events.id"]))
sa.Index("ix_provider_inbox_state", provider_inbox.c.tenant_id, provider_inbox.c.state, provider_inbox.c.created_at)
