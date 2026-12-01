"""0029 sealed quarantine models; no runtime table or ciphertext capability.

CHECK text is shared with the immutable0029 DDL snapshot to keep one exact
schema contract. The new head replaces only the old metadata hard-zero CHECK;
it never edits the0028 migration or function bodies.
"""
import re

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB

from . import models as m
from . import identity_models as identity
from . import inbox_storage_models as old
from . import media_storage_0029_sql as sql

OWNER_ROLE = sql.OWNER_ROLE
MAINTENANCE_ROLE = sql.MAINTENANCE_ROLE
METADATA_BUDGET = 65536
MAX_BYTES = 2097152
SLOT_NUMBERS = sql.SLOT_NUMBERS


def _column(name, datatype, *, nullable=False, default=None, primary=False):
    kwargs = {"nullable": nullable, "primary_key": primary}
    if default is not None:
        kwargs["server_default"] = sa.text(default)
    return sa.Column(name, datatype, **kwargs)


def _uuid(name, **kwargs):
    return _column(name, UUID(as_uuid=True), **kwargs)


def _time(name, **kwargs):
    return _column(name, sa.DateTime(timezone=True), **kwargs)


def _checks(table):
    statement = next(value for value in sql.SCHEMA_SQL if value.startswith(f"CREATE TABLE public.{table} ("))
    result = []
    for match in re.finditer(r"CONSTRAINT (ck_[a-z0-9_]+) CHECK\(", statement):
        start, depth, quoted, offset = match.end(), 1, False, match.end()
        while offset < len(statement) and depth:
            character = statement[offset]
            if character == "'":
                if quoted and offset + 1 < len(statement) and statement[offset + 1] == "'":
                    offset += 2
                    continue
                quoted = not quoted
            elif not quoted:
                depth += (character == "(") - (character == ")")
            offset += 1
        if depth or quoted:
            raise ValueError("media_snapshot_check_invalid")
        result.append(sa.CheckConstraint(statement[start:offset - 1], name=match.group(1)))
    return result


def _scope():
    return (_uuid("tenant_id"), _uuid("account_id"), _uuid("conversation_id"), _uuid("upload_id"))


def _upload_fk(name, *, use_alter=False):
    return sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "upload_id"],
        ["media_uploads.tenant_id", "media_uploads.account_id", "media_uploads.conversation_id", "media_uploads.id"],
        name=name, deferrable=True, initially="DEFERRED", use_alter=use_alter)


def _dimensions():
    return [_column(name, sa.BigInteger, default="0") for name in sql.DIMENSIONS]


admissions = sa.Table("media_storage_admissions", m.metadata, *_scope(),
    _column("declared_bytes", sa.BigInteger), _column("metadata_budget", sa.BigInteger),
    _column("admitted_xid", sa.Numeric(20, 0)), _time("admitted_at"), _uuid("subscription_id"), _uuid("period_id"),
    _column("cap_bytes", sa.BigInteger), _column("occupied_before", sa.BigInteger),
    sa.PrimaryKeyConstraint("upload_id"), sa.ForeignKeyConstraint(["tenant_id"], ["workspaces.id"]),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "upload_id"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id"], name="fk_media_admission_conversation"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id"], ["billing_subscriptions.tenant_id", "billing_subscriptions.id"], name="fk_media_admission_subscription"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "period_id"],
        ["billing_periods.tenant_id", "billing_periods.subscription_id", "billing_periods.id"], name="fk_media_admission_period"),
    _upload_fk("fk_media_admission_upload", use_alter=True), *_checks("media_storage_admissions"))

uploads = sa.Table("media_uploads", m.metadata, _uuid("id", primary=True),
    _uuid("tenant_id"), _uuid("account_id"), _uuid("conversation_id"), _uuid("blob_id"), _uuid("ticket_id"),
    _column("actor", JSONB), _uuid("uploader_user_id"), _uuid("uploader_membership_id"), _uuid("uploader_session_id"),
    _column("idempotency_key", sa.Text), _column("request_hash", sa.Text), _column("declared_bytes", sa.BigInteger),
    _column("plaintext_sha256", sa.Text), _column("declared_mime", sa.Text), _column("display_filename", sa.Text),
    _column("required_profile", sa.Integer, default="1"), _time("created_at"), _time("intent_expires_at"), _time("payload_expires_at"),
    _column("state", sa.Text, default="'reserved'"), _column("version", sa.BigInteger, default="1"),
    _time("committed_at", nullable=True), _time("terminal_at", nullable=True), _column("terminal_reason", sa.Text, nullable=True),
    _column("terminal_version", sa.BigInteger, nullable=True), _time("deleted_at", nullable=True),
    _column("delete_actor", JSONB, nullable=True), _column("delete_key", sa.Text, nullable=True), _column("delete_hash", sa.Text, nullable=True),
    _column("delete_version", sa.BigInteger, nullable=True), _column("synthetic", sa.Boolean),
    sa.ForeignKeyConstraint(["tenant_id"], ["workspaces.id"]), sa.UniqueConstraint("blob_id"), sa.UniqueConstraint("ticket_id"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "id"),
    sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "uploader_user_id", "uploader_membership_id", "uploader_session_id", "idempotency_key"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "id"],
        ["media_storage_admissions.tenant_id", "media_storage_admissions.account_id", "media_storage_admissions.conversation_id", "media_storage_admissions.upload_id"],
        name="fk_media_upload_admission"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id"], name="fk_media_upload_conversation"),
    sa.ForeignKeyConstraint(["tenant_id", "uploader_membership_id", "uploader_user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name="fk_media_upload_actor"),
    sa.ForeignKeyConstraint(["uploader_user_id", "uploader_session_id"], [identity.sessions.c.user_id, identity.sessions.c.id], name="fk_media_upload_session"),
    *_checks("media_uploads"))

blobs = sa.Table("media_blobs", m.metadata, *_scope(), _uuid("blob_id", primary=True),
    _column("plaintext_bytes", sa.BigInteger), _column("plaintext_sha256", sa.Text), _column("declared_mime", sa.Text),
    _column("ciphertext", sa.LargeBinary, nullable=True), _column("payload_nonce", sa.LargeBinary),
    _column("wrapped_dek", sa.LargeBinary, nullable=True), _column("wrap_nonce", sa.LargeBinary), _column("key_id", sa.Text),
    _column("aad_version", sa.Integer), _column("wrap_version", sa.BigInteger), _time("created_at"), _time("purged_at", nullable=True),
    sa.UniqueConstraint("upload_id"), sa.UniqueConstraint("tenant_id", "account_id", "conversation_id", "upload_id", "blob_id"),
    sa.UniqueConstraint("key_id", "wrap_nonce"), _upload_fk("fk_media_blob_upload"), *_checks("media_blobs"))

scan_jobs = sa.Table("media_scan_jobs", m.metadata, *_scope(), _uuid("id", primary=True),
    _column("required_profile", sa.Integer), _time("created_at"), _time("scan_expires_at"),
    _column("state", sa.Text, default="'pending'"), _time("terminal_at", nullable=True), sa.UniqueConstraint("upload_id"),
    _upload_fk("fk_media_job_upload"), *_checks("media_scan_jobs"))

metadata_slots = sa.Table("media_metadata_slots", m.metadata, *_scope(), _column("slot", sa.SmallInteger),
    _column("envelope", JSONB), _column("canonical_bytes", sa.BigInteger), sa.PrimaryKeyConstraint("upload_id", "slot"),
    _upload_fk("fk_media_slot_upload"), *_checks("media_metadata_slots"))

allocations = sa.Table("media_storage_allocations", m.metadata, *_scope(), *_dimensions(),
    _column("operation_xid", sa.Numeric(20, 0)), sa.PrimaryKeyConstraint("upload_id"),
    _upload_fk("fk_media_allocation_upload"), *_checks("media_storage_allocations"))
measurements = sa.Table("media_storage_measurements", m.metadata, *_scope(), *_dimensions(), sa.PrimaryKeyConstraint("upload_id"),
    _upload_fk("fk_media_measurement_upload"), *_checks("media_storage_measurements"))
source_usage = sa.Table("media_source_usage", m.metadata, _uuid("tenant_id", primary=True), *_dimensions(),
    sa.ForeignKeyConstraint(["tenant_id"], ["workspaces.id"]), *_checks("media_source_usage"))
tenant_usage = sa.Table("media_tenant_usage", m.metadata, _uuid("tenant_id", primary=True),
    *[_column(name, sa.BigInteger, default="0") for name in ("objects", "pending", "jobs", "receives")],
    sa.ForeignKeyConstraint(["tenant_id"], ["workspaces.id"]), *_checks("media_tenant_usage"))
account_usage = sa.Table("media_account_usage", m.metadata, _uuid("tenant_id"), _uuid("account_id"),
    _column("pending", sa.BigInteger, default="0"), _column("measured_pending", sa.BigInteger, default="0"),
    sa.PrimaryKeyConstraint("tenant_id", "account_id"), sa.ForeignKeyConstraint(["tenant_id", "account_id"],
        ["messenger_accounts.tenant_id", "messenger_accounts.id"], name="fk_media_account_usage"), *_checks("media_account_usage"))
receive_sessions = sa.Table("media_receive_sessions", m.metadata, _uuid("session_id", primary=True), _uuid("user_id"),
    _column("held", sa.BigInteger, default="0"), _column("measured_held", sa.BigInteger, default="0"),
    sa.ForeignKeyConstraint(["user_id", "session_id"], [identity.sessions.c.user_id, identity.sessions.c.id], name="fk_media_receive_session"),
    *_checks("media_receive_sessions"))
receive_controls = sa.Table("media_receive_controls", m.metadata, *_scope(), _uuid("session_id"),
    _column("generation", sa.BigInteger, default="0"), _uuid("lease_id", nullable=True),
    _column("state", sa.Text, default="'idle'"), _time("acquired_at", nullable=True), _time("deadline", nullable=True),
    sa.PrimaryKeyConstraint("upload_id"), _upload_fk("fk_media_receive_upload"),
    sa.ForeignKeyConstraint(["session_id"], ["media_receive_sessions.session_id"]), *_checks("media_receive_controls"))

sa.Index("ix_media_upload_listing", uploads.c.tenant_id, uploads.c.account_id, uploads.c.conversation_id, uploads.c.created_at.desc(), uploads.c.id.desc())
sa.Index("ix_media_upload_expiry", uploads.c.tenant_id, uploads.c.account_id, uploads.c.state, uploads.c.intent_expires_at, uploads.c.id)
sa.Index("ix_media_job_expiry", scan_jobs.c.tenant_id, scan_jobs.c.account_id, scan_jobs.c.state, scan_jobs.c.scan_expires_at, scan_jobs.c.upload_id)
sa.Index("ix_media_receive_held", receive_controls.c.session_id, receive_controls.c.state, receive_controls.c.deadline, receive_controls.c.upload_id)

for _constraint in tuple(old.resource_usage.constraints):
    if _constraint.name == "ck_media_resource_bounds":
        old.resource_usage.constraints.remove(_constraint)
old.resource_usage.append_constraint(sa.CheckConstraint(sql.MEDIA_USAGE_CHECK, name="ck_media_resource_bounds"))

ALL_TABLES = (uploads, blobs, scan_jobs, metadata_slots, admissions, allocations, measurements,
    source_usage, tenant_usage, account_usage, receive_controls, receive_sessions)
TENANT_TABLES = tuple(table for table in ALL_TABLES if "tenant_id" in table.c)
GUARDED_TENANT_TABLES = {table: ("media_protected_guard", "media_equal_guard")
    + (("media_source_delta",) if table.name in sql.SOURCE_TABLES else ())
    + (("media_allocation_delta",) if table is allocations else ()) for table in ALL_TABLES}
GUARDED_TENANT_TABLES[old.resource_usage] = ("media_equal_guard",)
