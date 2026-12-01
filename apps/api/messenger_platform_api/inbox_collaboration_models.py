"""Private account-scoped collaboration; independent from customer messages/events."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB, TSVECTOR

from . import models as m
from . import conversation_models as cm  # noqa: F401 -- resolve exact conversation FKs

MAINTENANCE_ROLE = "messenger_inbox_maintenance"
COLOR_ALLOWLIST = ("gray", "red", "orange", "yellow", "green", "blue", "purple")
RESOURCE_POLICY_VERSION = 1
RESOURCE_LIMITS = {"notes": 100000, "revisions": 500000, "mentions": 1000000,
    "markers": 200000, "changes": 1000000}
LABELS_PER_ACCOUNT = 1000
REPLIES_PER_ACCOUNT = 1000
LABELS_PER_CONVERSATION = 20
MENTIONS_PER_REVISION = 10


def _account():
    return sa.Column("account_id", UUID(as_uuid=True), nullable=False)


def _synthetic():
    return sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true())


def _updated():
    return sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _actor_fk(prefix, name):
    return sa.ForeignKeyConstraint(["tenant_id", prefix + "_membership_id", prefix + "_user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name=name)


def _account_fk(name):
    return sa.ForeignKeyConstraint(["tenant_id", "account_id"],
        ["messenger_accounts.tenant_id", "messenger_accounts.id"], name=name)


def _conversation_fk(name):
    return sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id"], name=name)


notes = sa.Table("inbox_notes", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("note_sequence", sa.BigInteger, nullable=False),
    sa.Column("author_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("author_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("author_membership_generation", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("redacted_at", sa.DateTime(timezone=True)), _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_inbox_note_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "id", name="uq_inbox_note_conversation"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "note_sequence", name="uq_inbox_note_sequence"),
    _conversation_fk("fk_inbox_note_conversation"), _actor_fk("author", "fk_inbox_note_author"),
    sa.CheckConstraint("version > 0 AND note_sequence > 0 AND author_membership_generation>0 "
        "AND isfinite(created_at) AND isfinite(updated_at) "
        "AND (redacted_at IS NULL OR isfinite(redacted_at))", name="ck_inbox_note_version"))
sa.Index("ix_inbox_note_timeline", notes.c.tenant_id, notes.c.account_id,
    notes.c.conversation_id, notes.c.note_sequence)

note_revisions = sa.Table("inbox_note_revisions", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("note_id", UUID(as_uuid=True), nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False), sa.Column("action", sa.Text, nullable=False),
    sa.Column("body", sa.Text), sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("original_content_bytes", sa.BigInteger, nullable=False),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("body_expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("body_purged_at", sa.DateTime(timezone=True)),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("search_vector", TSVECTOR, sa.Computed("to_tsvector('simple'::regconfig, coalesce(body,''))", persisted=True)),
    _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "note_id", "version",
        name="uq_inbox_note_revision_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "note_id"],
        ["inbox_notes.tenant_id", "inbox_notes.account_id", "inbox_notes.conversation_id", "inbox_notes.id"],
        name="fk_inbox_note_revision_note"), _actor_fk("actor", "fk_inbox_note_revision_actor"),
    sa.CheckConstraint("version > 0 AND action IN ('create','edit','redact') AND "
        "((action='create' AND version=1) OR (action IN ('edit','redact') AND version>1))",
        name="ck_inbox_note_revision_version"),
    sa.CheckConstraint("content_hash ~ '^[0-9a-f]{64}$' AND original_content_bytes BETWEEN 0 AND 16000 "
        "AND ((action='redact' AND body IS NULL AND original_content_bytes=0) OR "
        "(action IN ('create','edit') AND original_content_bytes>0 AND ((body IS NOT NULL "
        "AND length(body) BETWEEN 1 AND 4000 AND octet_length(body)=original_content_bytes AND length(btrim(body))>0 "
        "AND body_purged_at IS NULL) OR (body IS NULL AND body_purged_at IS NOT NULL))))",
        name="ck_inbox_note_revision_content"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(occurred_at) AND isfinite(body_expires_at) "
        "AND body_expires_at >= occurred_at AND (body_purged_at IS NULL OR "
        "(isfinite(body_purged_at) AND body_purged_at >= body_expires_at))", name="ck_inbox_note_revision_retention"))
sa.Index("ix_inbox_note_revision_search", note_revisions.c.search_vector, postgresql_using="gin")
sa.Index("ix_inbox_note_revision_expiry", note_revisions.c.tenant_id, note_revisions.c.body_expires_at,
    note_revisions.c.id, postgresql_where=sa.text("body IS NOT NULL"))

note_mentions = sa.Table("inbox_note_mentions", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("note_id", UUID(as_uuid=True), nullable=False), sa.Column("version", sa.BigInteger, nullable=False),
    sa.Column("target_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("target_membership_generation", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("target_user_id", UUID(as_uuid=True), nullable=False), _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", "target_membership_id", "target_membership_generation", "target_user_id",
        name="uq_inbox_mention_target_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "note_id", "version", "target_membership_id",
        name="uq_inbox_mention_revision_target"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "note_id", "version"],
        ["inbox_note_revisions.tenant_id", "inbox_note_revisions.account_id", "inbox_note_revisions.conversation_id",
         "inbox_note_revisions.note_id", "inbox_note_revisions.version"], name="fk_inbox_mention_revision"),
    _actor_fk("target", "fk_inbox_mention_target"),
    sa.CheckConstraint("target_membership_generation>0", name="ck_inbox_mention_generation"))
sa.Index("ix_inbox_mention_queue", note_mentions.c.tenant_id, note_mentions.c.target_membership_id,
    note_mentions.c.account_id, note_mentions.c.created_at, note_mentions.c.id)

mention_receipts = sa.Table("inbox_mention_receipts", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("mention_id", UUID(as_uuid=True), nullable=False),
    sa.Column("target_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("target_membership_generation", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("target_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("seen_at", sa.DateTime(timezone=True)), _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "mention_id", "target_membership_id", "target_membership_generation",
        name="uq_inbox_mention_receipt"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "mention_id", "target_membership_id", "target_membership_generation", "target_user_id"],
        ["inbox_note_mentions.tenant_id", "inbox_note_mentions.account_id", "inbox_note_mentions.id",
         "inbox_note_mentions.target_membership_id", "inbox_note_mentions.target_membership_generation",
         "inbox_note_mentions.target_user_id"], name="fk_inbox_receipt_mention"),
    _actor_fk("target", "fk_inbox_receipt_target"),
    sa.CheckConstraint("target_membership_generation>0 AND isfinite(created_at) "
        "AND (seen_at IS NULL OR isfinite(seen_at))", name="ck_inbox_receipt_time"))

labels = sa.Table("inbox_labels", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("name", sa.Text, nullable=False), sa.Column("name_key", sa.Text, nullable=False),
    sa.Column("color", sa.Text, nullable=False), sa.Column("version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("archived_at", sa.DateTime(timezone=True)),
    sa.Column("creator_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("creator_membership_id", UUID(as_uuid=True), nullable=False), _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_inbox_label_scope"),
    _account_fk("fk_inbox_label_account"), _actor_fk("creator", "fk_inbox_label_creator"),
    sa.CheckConstraint("version > 0 AND length(name) BETWEEN 1 AND 64 AND octet_length(name)<=256 "
        "AND length(btrim(name))>0 AND length(name_key) BETWEEN 1 AND 256 AND octet_length(name_key)<=1024 "
        "AND color IN ('gray','red','orange','yellow','green','blue','purple')",
        name="ck_inbox_label_content"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(updated_at) AND "
        "(archived_at IS NULL OR isfinite(archived_at))", name="ck_inbox_label_time"))
sa.Index("uq_inbox_label_active_name", labels.c.tenant_id, labels.c.account_id, labels.c.name_key,
    unique=True, postgresql_where=sa.text("archived_at IS NULL"))
sa.Index("ix_inbox_label_catalog", labels.c.tenant_id, labels.c.account_id, labels.c.created_at, labels.c.id)

conversation_labels = sa.Table("conversation_labels", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("label_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_membership_id", UUID(as_uuid=True), nullable=False), _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "label_id", name="uq_conversation_label"),
    _conversation_fk("fk_conversation_label_conversation"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "label_id"],
        ["inbox_labels.tenant_id", "inbox_labels.account_id", "inbox_labels.id"], name="fk_conversation_label_label"),
    _actor_fk("actor", "fk_conversation_label_actor"))
sa.Index("ix_conversation_label_filter", conversation_labels.c.tenant_id, conversation_labels.c.account_id,
    conversation_labels.c.label_id, conversation_labels.c.conversation_id)

saved_replies = sa.Table("inbox_saved_replies", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("archived_at", sa.DateTime(timezone=True)),
    sa.Column("creator_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("creator_membership_id", UUID(as_uuid=True), nullable=False), _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_inbox_saved_reply_scope"),
    _account_fk("fk_inbox_saved_reply_account"), _actor_fk("creator", "fk_inbox_saved_reply_creator"),
    sa.CheckConstraint("version > 0 AND isfinite(created_at) AND isfinite(updated_at) "
        "AND (archived_at IS NULL OR isfinite(archived_at))", name="ck_inbox_saved_reply_version"))
sa.Index("ix_inbox_saved_reply_catalog", saved_replies.c.tenant_id, saved_replies.c.account_id,
    saved_replies.c.created_at, saved_replies.c.id)

saved_reply_revisions = sa.Table("inbox_saved_reply_revisions", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("saved_reply_id", UUID(as_uuid=True), nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False), sa.Column("action", sa.Text, nullable=False),
    sa.Column("title", sa.Text), sa.Column("body", sa.Text),
    sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("original_content_bytes", sa.BigInteger, nullable=False),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("body_expires_at", sa.DateTime(timezone=True)),
    sa.Column("body_purged_at", sa.DateTime(timezone=True)),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("search_vector", TSVECTOR, sa.Computed(
        "to_tsvector('simple'::regconfig, coalesce(title,'') || ' ' || coalesce(body,''))", persisted=True)),
    _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "saved_reply_id", "version", name="uq_inbox_saved_reply_revision_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "saved_reply_id"],
        ["inbox_saved_replies.tenant_id", "inbox_saved_replies.account_id", "inbox_saved_replies.id"],
        name="fk_inbox_saved_reply_revision_reply"), _actor_fk("actor", "fk_inbox_saved_reply_revision_actor"),
    sa.CheckConstraint("version > 0 AND action IN ('create','edit','archive') AND "
        "((action='create' AND version=1) OR (action IN ('edit','archive') AND version>1))",
        name="ck_inbox_saved_reply_revision_version"),
    sa.CheckConstraint("content_hash ~ '^[0-9a-f]{64}$' AND original_content_bytes BETWEEN 0 AND 16480 "
        "AND ((action='archive' AND title IS NULL AND body IS NULL AND original_content_bytes=0) OR "
        "(action IN ('create','edit') AND original_content_bytes>0 AND ((title IS NOT NULL AND body IS NOT NULL "
        "AND length(title) BETWEEN 1 AND 120 AND octet_length(title)<=480 AND length(btrim(title))>0 "
        "AND length(body) BETWEEN 1 AND 4000 AND octet_length(body)<=16000 AND length(btrim(body))>0 "
        "AND octet_length(title)+octet_length(body)=original_content_bytes AND body_purged_at IS NULL) "
        "OR (title IS NULL AND body IS NULL AND body_purged_at IS NOT NULL))))", name="ck_inbox_saved_reply_revision_content"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(occurred_at) AND "
        "(body_expires_at IS NULL OR (isfinite(body_expires_at) AND body_expires_at >= occurred_at)) "
        "AND (body_purged_at IS NULL OR isfinite(body_purged_at))", name="ck_inbox_saved_reply_revision_retention"))
sa.Index("ix_inbox_saved_reply_revision_search", saved_reply_revisions.c.search_vector, postgresql_using="gin")

read_markers = sa.Table("inbox_read_markers", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("membership_id", UUID(as_uuid=True), nullable=False), sa.Column("user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("membership_generation", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("seen_inbound_sequence", sa.BigInteger, nullable=False, server_default="0"),
    _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "membership_id", "membership_generation",
        name="uq_inbox_read_marker"),
    _conversation_fk("fk_inbox_read_marker_conversation"),
    sa.ForeignKeyConstraint(["tenant_id", "membership_id", "user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name="fk_inbox_read_marker_actor"),
    sa.CheckConstraint("membership_generation>0 AND seen_inbound_sequence >= 0 AND isfinite(created_at) AND isfinite(updated_at)",
        name="ck_inbox_read_marker_sequence"))

changes = sa.Table("inbox_changes", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("sequence", sa.BigInteger, nullable=False),
    sa.Column("command_scope", sa.Text, nullable=False), sa.Column("action", sa.Text, nullable=False),
    sa.Column("idempotency_key", sa.String(128), nullable=False), sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("response_snapshot", JSONB, nullable=False),
    sa.Column("resource_metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("retained_metadata_bytes", sa.BigInteger, nullable=False),
    sa.Column("object_version", sa.BigInteger, nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("conversation_id", UUID(as_uuid=True)), sa.Column("note_id", UUID(as_uuid=True)),
    sa.Column("label_id", UUID(as_uuid=True)), sa.Column("saved_reply_id", UUID(as_uuid=True)),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("idempotency_expires_at", sa.DateTime(timezone=True), nullable=False), _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "sequence", name="uq_inbox_change_sequence"),
    sa.UniqueConstraint("tenant_id", "account_id", "command_scope", "idempotency_key", name="uq_inbox_change_command"),
    _account_fk("fk_inbox_change_account"), _conversation_fk("fk_inbox_change_conversation"),
    _actor_fk("actor", "fk_inbox_change_actor"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "note_id"],
        ["inbox_notes.tenant_id", "inbox_notes.account_id", "inbox_notes.conversation_id", "inbox_notes.id"],
        name="fk_inbox_change_note"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "label_id"],
        ["inbox_labels.tenant_id", "inbox_labels.account_id", "inbox_labels.id"], name="fk_inbox_change_label"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "saved_reply_id"],
        ["inbox_saved_replies.tenant_id", "inbox_saved_replies.account_id", "inbox_saved_replies.id"], name="fk_inbox_change_reply"),
    sa.CheckConstraint("sequence > 0 AND object_version > 0 AND length(command_scope) BETWEEN 1 AND 256 "
        "AND command_scope ~ '^[!-~]+$' AND length(action) BETWEEN 1 AND 64 AND action ~ '^[a-z_]+$' "
        "AND length(idempotency_key) BETWEEN 1 AND 128 AND idempotency_key ~ '^[!-~]+$' "
        "AND request_hash ~ '^[0-9a-f]{64}$' AND (note_id IS NULL OR conversation_id IS NOT NULL)",
        name="ck_inbox_change_command"),
    sa.CheckConstraint("jsonb_typeof(response_snapshot)='object' AND pg_column_size(response_snapshot)<=16384 "
        "AND NOT jsonb_path_exists(response_snapshot, '$.** ? (@.type() == \"object\").keyvalue() ? "
        "(@.key == \"body\" || @.key == \"text\" || @.key == \"title\" || "
        "@.key == \"name\" || @.key == \"snippet\" || @.key == \"preview\")')",
        name="ck_inbox_change_response"),
    sa.CheckConstraint("jsonb_typeof(resource_metadata)='object' AND pg_column_size(resource_metadata)<=2048 "
        "AND (resource_metadata - 'label_name' - 'color')='{}'::jsonb "
        "AND (NOT resource_metadata ? 'label_name' OR (jsonb_typeof(resource_metadata->'label_name')='string' "
        "AND length(resource_metadata->>'label_name') BETWEEN 1 AND 64 "
        "AND octet_length(resource_metadata->>'label_name')<=256)) "
        "AND (NOT resource_metadata ? 'color' OR resource_metadata->>'color' "
        "IN ('gray','red','orange','yellow','green','blue','purple')) "
        "AND retained_metadata_bytes BETWEEN 1 AND 32768", name="ck_inbox_change_metadata"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(occurred_at) AND isfinite(idempotency_expires_at) "
        "AND idempotency_expires_at >= occurred_at + interval '7 days'", name="ck_inbox_change_retention"))
sa.Index("ix_inbox_change_replay", changes.c.tenant_id, changes.c.account_id, changes.c.idempotency_expires_at, changes.c.id)

resource_usage = sa.Table("inbox_resource_usage", m.metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    *(sa.Column(counter, sa.BigInteger, nullable=False, server_default="0") for counter in
      ("retained_content_bytes", "notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes")),
    sa.Column("policy_version", sa.Integer, nullable=False, server_default="1"), _updated(),
    sa.CheckConstraint("retained_content_bytes>=0 AND notes BETWEEN 0 AND 100000 "
        "AND revisions BETWEEN 0 AND 500000 AND mentions BETWEEN 0 AND 1000000 "
        "AND markers BETWEEN 0 AND 200000 AND labels>=0 AND saved_replies>=0 AND changes BETWEEN 0 AND 1000000 "
        "AND policy_version=1 AND isfinite(updated_at)", name="ck_inbox_resource_bounds"))

TENANT_TABLES = (notes, note_revisions, note_mentions, mention_receipts, labels, conversation_labels,
    saved_replies, saved_reply_revisions, read_markers, changes, resource_usage)
IMMUTABLE_TENANT_TABLES = {note_revisions: "inbox_note_revision_immutable",
    note_mentions: "inbox_note_mention_immutable", saved_reply_revisions: "inbox_saved_reply_revision_immutable",
    changes: "inbox_change_immutable"}
GUARDED_TENANT_TABLES = {notes: ("inbox_note_guard", "inbox_current_revision_guard"),
    note_revisions: ("inbox_note_revision_immutable", "inbox_note_revision_insert", "inbox_current_revision_guard"),
    note_mentions: ("inbox_note_mention_immutable", "inbox_note_mention_insert"),
    mention_receipts: ("inbox_mention_receipt_guard",), labels: ("inbox_label_guard",),
    conversation_labels: ("inbox_label_link_guard",),
    saved_replies: ("inbox_saved_reply_guard", "inbox_current_revision_guard"),
    saved_reply_revisions: ("inbox_saved_reply_revision_immutable", "inbox_saved_reply_revision_insert", "inbox_current_revision_guard"),
    read_markers: ("inbox_read_marker_guard",), changes: ("inbox_change_immutable",),
    resource_usage: ("inbox_resource_guard",)}
