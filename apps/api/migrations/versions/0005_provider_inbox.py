"""Durable internal connector ingestion and inbound message identity."""
import re
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB
from alembic import context, op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    op.add_column("messages", sa.Column("direction", sa.Text, nullable=False, server_default="outbound"))
    op.add_column("messages", sa.Column("source", sa.Text, nullable=False, server_default="live"))
    for field in ("operation_id", "idempotency_key", "request_hash", "idempotency_expires_at", "not_before", "expires_at"):
        op.alter_column("messages", field, nullable=True)
    op.create_check_constraint("ck_message_direction", "messages", "direction IN ('inbound','outbound')")
    op.create_check_constraint("ck_message_source", "messages", "source IN ('live','history_import')")
    op.create_check_constraint("ck_outbound_command_fields", "messages",
        "direction='inbound' OR (operation_id IS NOT NULL AND idempotency_key IS NOT NULL AND request_hash IS NOT NULL AND idempotency_expires_at IS NOT NULL AND not_before IS NOT NULL AND expires_at IS NOT NULL)")
    op.create_index("uq_inbound_provider_message", "messages", ["tenant_id", "account_id", "chat_id", "provider_message_id"],
        unique=True, postgresql_where=sa.text("direction='inbound' AND provider_message_id IS NOT NULL"))
    op.create_table("connector_credentials",
        sa.Column("id", UUID(as_uuid=True), primary_key=True), sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("connector_type", sa.Text, nullable=False), sa.Column("verifier", sa.String(64), nullable=False),
        sa.Column("grant_proof", UUID(as_uuid=True), nullable=False), sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "id"), sa.CheckConstraint("generation >= 1"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]))
    op.create_table("provider_inbox_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True), sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("connector_type", sa.Text, nullable=False), sa.Column("credential_id", UUID(as_uuid=True), nullable=False),
        sa.Column("provider_event_id", sa.Text, nullable=False), sa.Column("event_kind", sa.Text, nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False), sa.Column("payload", JSONB, nullable=False),
        sa.Column("state", sa.Text, nullable=False), sa.Column("error_code", sa.Text), sa.Column("message_id", UUID(as_uuid=True)),
        sa.Column("processed_at", sa.DateTime(timezone=True)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "generation", "connector_type", "event_kind", "provider_event_id", name="uq_provider_receipt_scope"),
        sa.UniqueConstraint("tenant_id", "account_id", "id"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "credential_id"], ["connector_credentials.tenant_id", "connector_credentials.account_id", "connector_credentials.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]))
    op.create_table("delivery_evidence",
        sa.Column("id", UUID(as_uuid=True), primary_key=True), sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("message_id", UUID(as_uuid=True), nullable=False),
        sa.Column("receipt_id", UUID(as_uuid=True), nullable=False), sa.Column("status", sa.Text, nullable=False),
        sa.Column("proof", JSONB, nullable=False), sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied", sa.Boolean, nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("receipt_id"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"], ["messages.tenant_id", "messages.account_id", "messages.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "receipt_id"], ["provider_inbox_events.tenant_id", "provider_inbox_events.account_id", "provider_inbox_events.id"]))
    op.create_index("ix_provider_inbox_state", "provider_inbox_events", ["tenant_id", "state", "created_at"])
    for name in ("connector_credentials", "provider_inbox_events", "delivery_evidence"):
        op.execute(sa.text(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY'))
        predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{name}" USING ({predicate}) WITH CHECK ({predicate})'))
        permissions = "SELECT, INSERT" if name == "delivery_evidence" else "SELECT, INSERT, UPDATE"
        op.execute(sa.text(f'GRANT {permissions} ON "{name}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
