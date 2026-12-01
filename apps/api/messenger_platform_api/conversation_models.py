"""Tenant/account conversation identity and append-only ownership replay journal."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB

from . import models as m

contacts = sa.Table("contacts", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_user_id", sa.Text, nullable=False),
    sa.Column("identity_evidence", sa.Text, nullable=False, server_default="requested_destination"),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "provider_user_id", name="uq_contact_provider_identity"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_contact_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", "provider_user_id", name="uq_contact_conversation_identity"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.CheckConstraint("length(provider_user_id) BETWEEN 1 AND 512", name="ck_contact_provider_identity"),
    sa.CheckConstraint("identity_evidence IN ('requested_destination','authenticated_incoming')",
        name="ck_contact_identity_evidence"))

conversations = sa.Table("conversations", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("destination_kind", sa.Text, nullable=False), sa.Column("destination_id", sa.Text, nullable=False),
    sa.Column("primary_contact_id", UUID(as_uuid=True)),
    sa.Column("assignee_membership_id", UUID(as_uuid=True)),
    sa.Column("control_mode", sa.Text, nullable=False, server_default="shared"),
    sa.Column("status", sa.Text, nullable=False, server_default="open"),
    sa.Column("control_version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("next_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("next_note_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("labels_version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("last_inbound_live_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("last_answered_inbound_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("attention_version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("last_live_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("last_activity_at", sa.DateTime(timezone=True)),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "destination_kind", "destination_id",
        name="uq_conversation_destination"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_conversation_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", "destination_kind", "destination_id",
        name="uq_conversation_message_identity"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "primary_contact_id", "destination_id"],
        ["contacts.tenant_id", "contacts.account_id", "contacts.id", "contacts.provider_user_id"],
        name="fk_conversation_primary_contact"),
    sa.ForeignKeyConstraint(["tenant_id", "assignee_membership_id"], ["memberships.tenant_id", "memberships.id"],
        name="fk_conversation_assignee"),
    sa.CheckConstraint("destination_kind IN ('chat','user') AND length(destination_id) BETWEEN 1 AND 512 "
        "AND (destination_kind='user' OR primary_contact_id IS NULL)", name="ck_conversation_destination"),
    sa.CheckConstraint("control_mode IN ('shared','manual') AND status IN ('open','resolved')",
        name="ck_conversation_control"),
    sa.CheckConstraint("control_version > 0 AND next_sequence >= 0 AND last_live_sequence >= 0 "
        "AND last_live_sequence <= next_sequence", name="ck_conversation_sequences"),
    sa.CheckConstraint("(last_live_sequence=0 AND last_activity_at IS NULL) OR "
        "(last_live_sequence>0 AND last_activity_at IS NOT NULL)", name="ck_conversation_live_activity"),
    sa.CheckConstraint("next_note_sequence >= 0 AND labels_version > 0 AND attention_version > 0 "
        "AND last_inbound_live_sequence >= 0 AND last_inbound_live_sequence <= next_sequence "
        "AND last_answered_inbound_sequence >= 0 AND last_answered_inbound_sequence <= last_inbound_live_sequence",
        name="ck_conversation_attention"))
sa.Index("ix_conversation_activity", conversations.c.tenant_id, conversations.c.account_id,
    conversations.c.last_activity_at, conversations.c.id)

changes = sa.Table("conversation_changes", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("control_version", sa.BigInteger, nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("actor_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("action", sa.Text, nullable=False), sa.Column("idempotency_key", sa.String(128), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False), sa.Column("response_snapshot", JSONB, nullable=False),
    sa.Column("old_assignee_membership_id", UUID(as_uuid=True)),
    sa.Column("new_assignee_membership_id", UUID(as_uuid=True)),
    sa.Column("old_control_mode", sa.Text, nullable=False), sa.Column("new_control_mode", sa.Text, nullable=False),
    sa.Column("old_status", sa.Text, nullable=False), sa.Column("new_status", sa.Text, nullable=False),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "idempotency_key",
        name="uq_conversation_change_idempotency"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "control_version",
        name="uq_conversation_change_version"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "actor_membership_id", "actor_user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name="fk_conversation_change_actor"),
    sa.ForeignKeyConstraint(["tenant_id", "old_assignee_membership_id"], ["memberships.tenant_id", "memberships.id"],
        name="fk_conversation_change_old_assignee"),
    sa.ForeignKeyConstraint(["tenant_id", "new_assignee_membership_id"], ["memberships.tenant_id", "memberships.id"],
        name="fk_conversation_change_new_assignee"),
    sa.CheckConstraint("control_version > 1 AND action IN ('claim','release','assign','takeover',"
        "'resume_automation','status')", name="ck_conversation_change_action"),
    sa.CheckConstraint("length(idempotency_key) BETWEEN 1 AND 128 AND request_hash ~ '^[0-9a-f]{64}$'",
        name="ck_conversation_change_request"),
    sa.CheckConstraint("jsonb_typeof(response_snapshot)='object' AND pg_column_size(response_snapshot) <= 65536",
        name="ck_conversation_change_response"),
    sa.CheckConstraint("old_control_mode IN ('shared','manual') AND new_control_mode IN ('shared','manual') "
        "AND old_status IN ('open','resolved') AND new_status IN ('open','resolved')",
        name="ck_conversation_change_control"))
