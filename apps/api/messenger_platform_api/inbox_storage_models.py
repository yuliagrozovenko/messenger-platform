"""0028 storage authority; protected proof rows are not runtime write surfaces."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import models as m
from . import inbox_collaboration_models as ic  # noqa: F401 -- scoped foreign keys

OWNER_ROLE = "messenger_media_storage_owner"
INBOX_DIMENSIONS = ("bytes", "notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes")
MEDIA_DIMENSIONS = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")


def _xid(name):
    return sa.Column(name, sa.Numeric(20, 0), nullable=False)


def _scope():
    return (sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False),
        sa.Column("family", sa.Text, nullable=False), sa.Column("object_id", UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", UUID(as_uuid=True)), sa.Column("note_id", UUID(as_uuid=True)),
        sa.Column("label_id", UUID(as_uuid=True)), sa.Column("saved_reply_id", UUID(as_uuid=True)))


def _scope_constraints(prefix):
    return (sa.PrimaryKeyConstraint("tenant_id", "family", "object_id"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "note_id"],
            ["inbox_notes.tenant_id", "inbox_notes.account_id", "inbox_notes.conversation_id", "inbox_notes.id"],
            name=f"fk_{prefix}_note"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "label_id"],
            ["inbox_labels.tenant_id", "inbox_labels.account_id", "inbox_labels.id"], name=f"fk_{prefix}_label"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "saved_reply_id"],
            ["inbox_saved_replies.tenant_id", "inbox_saved_replies.account_id", "inbox_saved_replies.id"], name=f"fk_{prefix}_reply"),
        sa.CheckConstraint("(family='note' AND note_id=object_id AND conversation_id IS NOT NULL "
            "AND note_id IS NOT NULL AND label_id IS NULL AND saved_reply_id IS NULL) OR "
            "(family='label' AND label_id=object_id AND label_id IS NOT NULL AND conversation_id IS NULL "
            "AND note_id IS NULL AND saved_reply_id IS NULL) OR "
            "(family='saved_reply' AND saved_reply_id=object_id AND saved_reply_id IS NOT NULL "
            "AND conversation_id IS NULL AND note_id IS NULL AND label_id IS NULL)", name=f"ck_{prefix}_scope"))


resource_usage = sa.Table("media_resource_usage", m.metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    *(sa.Column(f"inbox_measured_{name}", sa.BigInteger, nullable=False, server_default="0") for name in INBOX_DIMENSIONS),
    *(sa.Column(name, sa.BigInteger, nullable=False, server_default="0") for name in MEDIA_DIMENSIONS),
    sa.Column("prepared_xid", sa.Numeric(20, 0), nullable=False, server_default="0"),
    sa.Column("policy_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.CheckConstraint(" AND ".join(f"inbox_measured_{name}>=0" for name in INBOX_DIMENSIONS)
        + " AND " + " AND ".join(f"{name}=0" for name in MEDIA_DIMENSIONS)
        + " AND prepared_xid BETWEEN 0 AND 18446744073709551615 AND policy_version=1 AND isfinite(updated_at)",
        name="ck_media_resource_bounds"))

births = sa.Table("inbox_storage_births", m.metadata, *_scope(), _xid("born_xid"),
    sa.Column("born_at", sa.DateTime(timezone=True), nullable=False), *_scope_constraints("inbox_storage_birth"),
    sa.CheckConstraint("born_xid BETWEEN 1 AND 18446744073709551615 AND isfinite(born_at)", name="ck_inbox_storage_birth_xid"))

receipt_charges = sa.Table("inbox_storage_receipt_charges", m.metadata,
    sa.Column("receipt_id", UUID(as_uuid=True), sa.ForeignKey("inbox_changes.id"), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("receipt_sequence", sa.BigInteger, nullable=False),
    _xid("inserted_xid"), sa.Column("canonical_bytes", sa.BigInteger, nullable=False),
    sa.Column("charged", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "receipt_sequence"],
        ["inbox_changes.tenant_id", "inbox_changes.account_id", "inbox_changes.sequence"], name="fk_inbox_storage_receipt_scope"),
    sa.CheckConstraint("inserted_xid BETWEEN 1 AND 18446744073709551615 AND canonical_bytes BETWEEN 1 AND 32768 "
        "AND receipt_sequence>0", name="ck_inbox_storage_receipt_bounds"))

cleanup_transitions = sa.Table("storage_cleanup_transitions", m.metadata, *_scope(),
    sa.Column("terminal_version", sa.BigInteger, nullable=False), _xid("transition_xid"),
    sa.Column("transitioned_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("cleanup_exempt", sa.Boolean, nullable=False),
    sa.Column("receipt_id", UUID(as_uuid=True), sa.ForeignKey("inbox_changes.id")),
    sa.Column("receipt_sequence", sa.BigInteger), sa.Column("canonical_bytes", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("bound_at", sa.DateTime(timezone=True)), *_scope_constraints("storage_cleanup"),
    sa.UniqueConstraint("receipt_id", name="uq_storage_cleanup_receipt"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "receipt_sequence"],
        ["inbox_changes.tenant_id", "inbox_changes.account_id", "inbox_changes.sequence"], name="fk_storage_cleanup_receipt_scope"),
    sa.CheckConstraint("terminal_version>1 AND transition_xid BETWEEN 1 AND 18446744073709551615 "
        "AND isfinite(transitioned_at) AND ((receipt_id IS NULL AND receipt_sequence IS NULL AND canonical_bytes=0 "
        "AND bound_at IS NULL) OR (receipt_id IS NOT NULL AND receipt_sequence IS NOT NULL AND receipt_sequence>0 AND canonical_bytes BETWEEN 1 AND 16384 "
        "AND bound_at IS NOT NULL AND isfinite(bound_at)))", name="ck_storage_cleanup_binding"))

TENANT_TABLES = (resource_usage, births, receipt_charges, cleanup_transitions)
for family, column in (("note", ic.changes.c.note_id), ("label", ic.changes.c.label_id), ("reply", ic.changes.c.saved_reply_id)):
    sa.Index(f"uq_inbox_storage_{family}_receipt", ic.changes.c.tenant_id, ic.changes.c.account_id,
        column, ic.changes.c.object_version, unique=True, postgresql_where=column.is_not(None))
GUARDED_TENANT_TABLES = {
    resource_usage: ("inbox_storage_protected_guard", "inbox_storage_equal_guard"),
    births: ("inbox_storage_protected_guard",),
    receipt_charges: ("inbox_storage_protected_guard", "inbox_storage_receipt_guard"),
    cleanup_transitions: ("inbox_storage_protected_guard", "inbox_storage_cleanup_guard"),
    **{table: ("inbox_storage_source_delta", "inbox_storage_equal_guard") for table in
        (ic.note_revisions, ic.note_mentions, ic.mention_receipts, ic.saved_reply_revisions, ic.read_markers, ic.changes)},
    **{table: ("inbox_storage_source_delta", "inbox_storage_equal_guard", "inbox_storage_parent_receipt_guard")
        for table in (ic.notes, ic.labels, ic.saved_replies)},
    ic.resource_usage: ("inbox_storage_equal_guard",),
}
