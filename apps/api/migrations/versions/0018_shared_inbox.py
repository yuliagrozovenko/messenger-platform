"""Durable conversation identity and controls; deterministic legacy message linkage.

Run with owned writers stopped. This transaction holds the message table lock
through backfill and validation; it does not promise an online expansion.
Historical columns, dispatch evidence, reservations and request hashes survive.
"""
import re

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import context, op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    op.execute(sa.text("LOCK TABLE messages IN ACCESS EXCLUSIVE MODE"))
    op.create_unique_constraint("uq_membership_tenant_id", "memberships", ["tenant_id", "id"])
    op.create_unique_constraint("uq_membership_tenant_actor", "memberships", ["tenant_id", "id", "user_id"])
    op.create_table("contacts",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False),
        sa.Column("provider_user_id", sa.Text, nullable=False),
        sa.Column("identity_evidence", sa.Text, nullable=False, server_default="requested_destination"),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "provider_user_id", name="uq_contact_provider_identity"),
        sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_contact_scope"),
        sa.UniqueConstraint("tenant_id", "account_id", "id", "provider_user_id", name="uq_contact_conversation_identity"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]),
        sa.CheckConstraint("length(provider_user_id) BETWEEN 1 AND 512", name="ck_contact_provider_identity"),
        sa.CheckConstraint("identity_evidence IN ('requested_destination','authenticated_incoming')",
            name="ck_contact_identity_evidence"))
    op.create_table("conversations",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False),
        sa.Column("destination_kind", sa.Text, nullable=False), sa.Column("destination_id", sa.Text, nullable=False),
        sa.Column("primary_contact_id", sa.UUID), sa.Column("assignee_membership_id", sa.UUID),
        sa.Column("control_mode", sa.Text, nullable=False, server_default="shared"),
        sa.Column("status", sa.Text, nullable=False, server_default="open"),
        sa.Column("control_version", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("next_sequence", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("last_live_sequence", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("last_activity_at", sa.DateTime(timezone=True)),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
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
            "(last_live_sequence>0 AND last_activity_at IS NOT NULL)", name="ck_conversation_live_activity"))
    op.create_index("ix_conversation_activity", "conversations", ["tenant_id", "account_id", "last_activity_at", "id"])
    op.create_table("conversation_changes",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("conversation_id", sa.UUID, nullable=False),
        sa.Column("control_version", sa.BigInteger, nullable=False),
        sa.Column("actor_user_id", sa.UUID, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_membership_id", sa.UUID, nullable=False),
        sa.Column("actor_session_id", sa.UUID, nullable=False),
        sa.Column("action", sa.Text, nullable=False), sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False), sa.Column("response_snapshot", JSONB, nullable=False),
        sa.Column("old_assignee_membership_id", sa.UUID), sa.Column("new_assignee_membership_id", sa.UUID),
        sa.Column("old_control_mode", sa.Text, nullable=False), sa.Column("new_control_mode", sa.Text, nullable=False),
        sa.Column("old_status", sa.Text, nullable=False), sa.Column("new_status", sa.Text, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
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
    for column in (sa.Column("conversation_id", sa.UUID), sa.Column("conversation_sequence", sa.BigInteger),
                   sa.Column("conversation_control_version", sa.BigInteger),
                   sa.Column("provider_timestamp", sa.DateTime(timezone=True)), sa.Column("actor_membership_id", sa.UUID)):
        op.add_column("messages", column)

    # An addressed user is not authenticated contact evidence. Preserve strings
    # exactly, including opaque IDs and IDs beyond JavaScript's integer range.
    op.execute(sa.text("""INSERT INTO contacts
        (id,tenant_id,account_id,provider_user_id,identity_evidence,synthetic,created_at)
        SELECT gen_random_uuid(),tenant_id,account_id,destination_id,'requested_destination',
               bool_and(synthetic),min(created_at)
        FROM messages WHERE destination_kind='user'
        GROUP BY tenant_id,account_id,destination_id"""))
    op.execute(sa.text("""INSERT INTO conversations
        (id,tenant_id,account_id,destination_kind,destination_id,primary_contact_id,synthetic,created_at)
        SELECT gen_random_uuid(),legacy.tenant_id,legacy.account_id,legacy.destination_kind,
               legacy.destination_id,contact.id,legacy.synthetic,legacy.created_at
        FROM (SELECT tenant_id,account_id,destination_kind,destination_id,bool_and(synthetic) AS synthetic,
                     min(created_at) AS created_at FROM messages
              GROUP BY tenant_id,account_id,destination_kind,destination_id) legacy
        LEFT JOIN contacts contact ON legacy.destination_kind='user'
             AND contact.tenant_id=legacy.tenant_id AND contact.account_id=legacy.account_id
             AND contact.provider_user_id=legacy.destination_id"""))
    op.execute(sa.text("""WITH ordered AS (
        SELECT id,row_number() OVER (PARTITION BY tenant_id,account_id,destination_kind,destination_id
                                    ORDER BY created_at,id) AS sequence FROM messages)
        UPDATE messages message SET conversation_id=conversation.id,conversation_sequence=ordered.sequence
        FROM conversations conversation,ordered
        WHERE ordered.id=message.id AND conversation.tenant_id=message.tenant_id
          AND conversation.account_id=message.account_id AND conversation.destination_kind=message.destination_kind
          AND conversation.destination_id=message.destination_id"""))
    op.execute(sa.text("""UPDATE messages message SET actor_membership_id=membership.id
        FROM memberships membership WHERE message.actor_origin='operator'
          AND membership.tenant_id=message.tenant_id AND membership.user_id=message.actor_user_id"""))
    # History receives a stable sequence but never replaces current live activity.
    # Provider timestamp and old control version stay NULL: neither is known.
    op.execute(sa.text("""UPDATE conversations conversation
        SET next_sequence=activity.next_sequence,last_live_sequence=activity.last_live_sequence,
            last_activity_at=activity.last_activity_at
        FROM (SELECT tenant_id,account_id,conversation_id,max(conversation_sequence) AS next_sequence,
                     coalesce(max(conversation_sequence) FILTER (WHERE source='live'),0) AS last_live_sequence,
                     max(created_at) FILTER (WHERE source='live') AS last_activity_at
              FROM messages GROUP BY tenant_id,account_id,conversation_id) activity
        WHERE conversation.tenant_id=activity.tenant_id AND conversation.account_id=activity.account_id
          AND conversation.id=activity.conversation_id"""))
    op.alter_column("messages", "conversation_id", nullable=False)
    op.alter_column("messages", "conversation_sequence", nullable=False)
    op.create_unique_constraint("uq_message_conversation_sequence", "messages",
        ["tenant_id", "account_id", "conversation_id", "conversation_sequence"])
    op.create_check_constraint("ck_message_conversation_sequence", "messages",
        "conversation_sequence > 0 AND (conversation_control_version IS NULL OR conversation_control_version > 0)")
    op.create_check_constraint("ck_message_actor_membership", "messages",
        "actor_membership_id IS NULL OR (actor_origin='operator' AND actor_user_id IS NOT NULL)")
    op.create_foreign_key("fk_message_conversation_identity", "messages", "conversations",
        ["tenant_id", "account_id", "conversation_id", "destination_kind", "destination_id"],
        ["tenant_id", "account_id", "id", "destination_kind", "destination_id"])
    op.create_foreign_key("fk_message_actor_membership", "messages", "memberships",
        ["tenant_id", "actor_membership_id", "actor_user_id"], ["tenant_id", "id", "user_id"])
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    for table in ("contacts", "conversations", "conversation_changes"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" USING ({predicate}) WITH CHECK ({predicate})'))
        permissions = "SELECT, INSERT" if table == "conversation_changes" else "SELECT, INSERT, UPDATE, DELETE"
        op.execute(sa.text(f'GRANT {permissions} ON "{table}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
